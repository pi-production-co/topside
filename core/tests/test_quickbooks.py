"""Tests: quickbooks."""
# ruff: noqa
from .common import (
    BrandSettings,
    Invoice,
    MaterialOrder,
    Permission,
    PipelineTestBase,
    QBO_DETAIL_REROOF,
    QBO_ESTIMATES,
    QBO_JOBCOST,
    QBO_OPEN,
    QBO_PO_SAMPLE,
    QBO_REAL_INV,
    QBO_REAL_PO,
    QBO_SAMPLE,
    SimpleUploadedFile,
    date,
    get_user_model,
    reverse,
)


class QuickbooksImportTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.j1 = self.job("scheduled", name="Pat Customer")
        self.j1.job_number = "5001"
        self.j1.save()
        self.j2 = self.job("scheduled", name="Solo Person", address="9 Elm Ct")

    def parse(self, text=QBO_SAMPLE):
        import io
        from .. import qbo_import
        return qbo_import.parse(io.StringIO(text))

    def test_title_lines_totals_and_payments_are_skipped_and_blank_cells_continue_the_invoice(self):
        invoices, skipped = self.parse()
        self.assertEqual([i["number"] for i in invoices], ["INV-1001", "INV-1002", "INV-1003"])
        first = invoices[0]
        self.assertEqual(len(first["lines"]), 2)
        self.assertEqual(first["total"], 220000)
        self.assertEqual(first["lines"][0]["unit"], 10000)
        self.assertEqual(first["open"], 40000)
        self.assertEqual(first["date"], "2026-01-05")
        self.assertIn("not an invoice", skipped)

    def test_a_file_without_the_needed_columns_is_refused_plainly(self):
        from .. import qbo_import
        with self.assertRaises(qbo_import.QboFileError):
            self.parse("Hello,World\n1,2\n")

    def test_matching_by_job_number_then_by_customer(self):
        from .. import qbo_import
        plan = qbo_import.make_plan(self.parse()[0])
        by = {r["number"]: r for r in plan}
        self.assertEqual((by["INV-1001"]["job"], by["INV-1001"]["how"]), (self.j1.pk, "number"))
        self.assertEqual((by["INV-1002"]["job"], by["INV-1002"]["how"]), (self.j2.pk, "customer"))
        self.assertEqual(by["INV-1003"]["status"], "unmatched")

    def test_apply_creates_invoice_lines_and_payment_and_skips_customer_matches_unless_asked(self):
        from .. import qbo_import
        from ..models import Invoice
        plan = qbo_import.make_plan(self.parse()[0])
        made = qbo_import.apply(plan)
        self.assertEqual(made["invoices"], 1)
        inv = Invoice.objects.get(job=self.j1)
        self.assertEqual(inv.total_cents, 220000)
        self.assertEqual(inv.paid_cents, 180000)
        self.assertEqual(inv.balance_cents, 40000)
        self.assertEqual(inv.source_ref, "INV-1001")
        self.assertFalse(Invoice.objects.filter(job=self.j2).exists())
        made = qbo_import.apply(qbo_import.make_plan(self.parse()[0]), include_customer_matches=True)
        self.assertEqual(Invoice.objects.filter(job=self.j2).count(), 1)

    def test_running_it_twice_does_not_duplicate(self):
        from .. import qbo_import
        from ..models import Invoice
        qbo_import.apply(qbo_import.make_plan(self.parse()[0]))
        plan = qbo_import.make_plan(self.parse()[0])
        self.assertEqual({r["number"]: r["status"] for r in plan}["INV-1001"], "duplicate")
        qbo_import.apply(plan)
        self.assertEqual(Invoice.objects.filter(job=self.j1).count(), 1)

    def test_page_preview_then_import_through_the_browser_flow(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from ..models import Invoice
        self.client.force_login(self.boss)
        r = self.client.post(reverse("qbo_import"), {"report": SimpleUploadedFile("r.csv", QBO_SAMPLE.encode())})
        self.assertContains(r, "matched by job number")
        r = self.client.post(reverse("qbo_import"), {"do": "import", "payments": "1"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Invoice.objects.filter(job=self.j1).count(), 1)
        self.assertEqual(self.client.get(reverse("qbo_import")).status_code, 200)

    def test_only_the_owner_may_open_the_page(self):
        u = get_user_model().objects.create_user("lim", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("qbo_import")).status_code, 403)


class QuickbooksRealReportTests(PipelineTestBase):
    """r93: layouts of the real QuickBooks reports (section rows, running Balance, Last-First names, Source Name)."""
    def setUp(self):
        super().setUp()
        self.hayes = self.job("scheduled", name="Pat and Sam Hayes", address="1 Oak St")
        self.hayes.sold_at = date(2026, 7, 16)
        self.hayes.save()
        self.hayes_old = self.job("complete", name="Pat and Sam Hayes", address="1 Oak St")
        self.hayes_old.sold_at = date(2026, 2, 10)
        self.hayes_old.save()

    def parse(self, text=QBO_REAL_INV, mode="invoices"):
        import io
        from .. import qbo_import
        return qbo_import.parse(io.StringIO(text, newline=""), mode)

    def test_section_rows_and_totals_are_not_lines_and_totals_are_right(self):
        invs, skipped = self.parse()
        by = {i["number"]: i for i in invs}
        self.assertEqual(by["29000807"]["total"], 150000)           # 1,850 less the 350 discount, the discount on its own section
        self.assertEqual(len(by["29000807"]["lines"]), 2)
        self.assertEqual(by["46146"]["total"], 217750)              # not 4,727.50 (the Total for Gutter row)
        self.assertEqual(by["46146"]["lines"][0]["qty"], "0.50")
        self.assertEqual(by["29000836"]["total"], 19900)
        self.assertGreaterEqual(skipped["section totals"], 4)

    def test_running_balance_column_is_not_taken_as_an_open_balance(self):
        invs, _ = self.parse()
        self.assertTrue(all(i["open"] is None for i in invs))

    def test_zero_dollar_invoice_and_empty_zero_line_are_dropped(self):
        invs, skipped = self.parse()
        self.assertNotIn("28999460-18", [i["number"] for i in invs])
        self.assertEqual(skipped["$0 invoices"], 1)
        self.assertEqual(skipped["empty $0 lines"], 1)

    def test_description_is_one_clean_line_with_section_name(self):
        invs, _ = self.parse()
        text = {i["number"]: i["lines"][-1]["text"] for i in invs}["29000807"]
        self.assertEqual(text, "Gutter - > Remove 200' of gutter screens > Clean out debris")

    def test_last_first_customer_with_job_date_finds_the_right_job(self):
        from .. import qbo_import
        plan = {r["number"]: r for r in qbo_import.make_plan(self.parse()[0])}
        r = plan["29000807"]
        self.assertEqual((r["status"], r["how"], r["job"]), ("ready", "date", self.hayes.pk))

    def test_two_jobs_on_the_same_date_are_left_unmatched(self):
        from .. import qbo_import
        self.hayes_old.sold_at = date(2026, 7, 16)
        self.hayes_old.save()
        r = {r["number"]: r for r in qbo_import.make_plan(self.parse()[0])}["29000807"]
        self.assertEqual(r["status"], "unmatched")

    def test_date_matches_import_without_ticking_but_name_only_matches_do_not(self):
        from .. import qbo_import
        from ..models import Invoice
        self.job("lead", name="Dana Lee", address="5 Elm St")
        made = qbo_import.apply(qbo_import.make_plan(self.parse()[0]))
        self.assertEqual(Invoice.objects.filter(job=self.hayes).count(), 1)
        self.assertEqual(made.get("skipped_customer"), 1)        # Lee, Dana: one job, no date match -> only with the box ticked

    def test_purchase_report_uses_source_name_as_vendor_and_name_as_customer(self):
        invs, skipped = self.parse(QBO_REAL_PO, "purchases")
        by = {i["number"]: i for i in invs}
        self.assertEqual((by["13571"]["vendor"], by["13571"]["customer"]), ("DC Roofing LLC", "Hayes, Pat and Sam:Re-roof 2026.02.10"))
        self.assertEqual(by["13655"]["customer"], "Lee Holdings:Re-roof 2026.07.30")       # the line that names the job wins
        self.assertEqual(by["13655"]["total"], 57590)
        self.assertEqual(by["13655"]["lines"][0]["text"], "Fasteners - Clamp")
        from .. import qbo_import
        plan = {r["number"]: r for r in qbo_import.make_plan(invs, "purchases")}
        self.assertEqual(plan["13571"]["job"], self.hayes_old.pk)

    def test_windows_text_file_uploads_and_balance_warning_shows(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.boss)
        r = self.client.post(reverse("qbo_import"), {"mode": "purchases", "report": SimpleUploadedFile("po.csv", QBO_REAL_PO.encode("cp1252"))})
        self.assertContains(r, "matched by customer and job date")
        r = self.client.post(reverse("qbo_import"), {"report": SimpleUploadedFile("inv.csv", QBO_REAL_INV.encode())})
        self.assertContains(r, "qbo-no-balance")


class QuickbooksOpenInvoiceTests(QuickbooksRealReportTests):
    def owed(self):
        import io
        from .. import qbo_import
        return qbo_import.parse_open(io.StringIO(QBO_OPEN, newline=""))

    def test_open_report_reads_invoices_and_counts_unapplied_credits(self):
        owed, info = self.owed()
        self.assertEqual(owed["29000807"], {"open": 40000, "due": "2026-08-19"})
        self.assertEqual(info["unapplied_n"], 1)
        self.assertEqual(info["unapplied_cents"], -10000)
        self.assertEqual(info["invoices_n"], 2)

    def test_not_on_the_open_list_means_paid_and_partial_is_the_difference(self):
        from .. import qbo_import
        plan = qbo_import.make_plan(self.parse()[0])
        qbo_import.apply_open(plan, self.owed()[0])
        by = {r["number"]: r for r in plan}
        self.assertEqual(by["29000807"]["open"], 40000)             # total 1,500.00, owes 400.00
        self.assertEqual(by["46146"]["open"], 0)                    # not on the list: paid in full
        s = qbo_import.summarize(plan)
        self.assertEqual(s["partly_n"], 1)

    def test_apply_records_the_payment_and_balance(self):
        from .. import qbo_import
        from ..models import Invoice
        plan = qbo_import.make_plan(self.parse()[0])
        qbo_import.apply_open(plan, self.owed()[0])
        qbo_import.apply(plan)
        inv = Invoice.objects.get(job=self.hayes, source_ref="29000807")
        self.assertEqual(inv.payments.get().amount_cents, 110000)
        self.assertEqual(inv.balance_cents, 40000)

    def test_second_import_adds_payments_to_invoices_already_brought_in_without_any(self):
        from .. import qbo_import
        from ..models import Invoice
        qbo_import.apply(qbo_import.make_plan(self.parse()[0]))
        inv = Invoice.objects.get(job=self.hayes, source_ref="29000807")
        self.assertEqual(inv.payments.count(), 0)
        plan = qbo_import.make_plan(self.parse()[0])
        qbo_import.apply_open(plan, self.owed()[0])
        made = qbo_import.apply(plan)
        self.assertEqual(made["duplicates"], 1)
        self.assertEqual(inv.payments.count(), 1)
        qbo_import.apply(plan)                                      # and a third time changes nothing
        self.assertEqual(inv.payments.count(), 1)

    def test_page_takes_both_files_and_shows_paid_counts(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.boss)
        r = self.client.post(reverse("qbo_import"), {"report": SimpleUploadedFile("inv.csv", QBO_REAL_INV.encode()),
                                                     "open_report": SimpleUploadedFile("open.csv", QBO_OPEN.encode())})
        self.assertContains(r, "qbo-paid-stats")
        self.assertContains(r, "not applied to any invoice")
        self.assertContains(r, "50001")                             # owed in QuickBooks but nothing to attach it to
        self.assertNotContains(r, "qbo-no-balance")

    def test_wrong_file_as_open_report_is_explained(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.boss)
        r = self.client.post(reverse("qbo_import"), {"report": SimpleUploadedFile("inv.csv", QBO_REAL_INV.encode()),
                                                     "open_report": SimpleUploadedFile("x.csv", QBO_REAL_INV.encode())}, follow=True)
        self.assertContains(r, "doesn")
        self.assertContains(r, "Open Invoices")


class QuickbooksJobCostTests(QuickbooksRealReportTests):
    def rows(self):
        import io
        from .. import qbo_import
        return qbo_import.parse_jobcost(io.StringIO(QBO_JOBCOST, newline=""))

    def test_parse_nests_customers_and_skips_totals_and_zero_cost(self):
        rows, skipped = self.rows()
        self.assertEqual([r["customer"] for r in rows], ["Hayes, Pat and Sam:Gutter 2026.07.16", "Hayes, Pat and Sam:Re-roof 2026.02.10",
                                                         "Alessi Keyes:NLR Station:General 2024.07.31 Panels"])
        self.assertEqual(rows[0]["total"], 120050)
        self.assertEqual(skipped["jobs with no cost"], 1)

    def test_wrong_file_is_explained(self):
        import io
        from .. import qbo_import
        with self.assertRaises(qbo_import.QboFileError):
            qbo_import.parse_jobcost(io.StringIO(QBO_REAL_INV, newline=""))

    def test_matches_by_customer_and_job_date_and_applies_cost(self):
        from .. import qbo_import
        plan = qbo_import.make_plan(self.rows()[0], "jobcost")
        by = {r["number"]: r for r in plan}
        self.assertEqual((by["Gutter 2026.07.16"]["status"], by["Gutter 2026.07.16"]["how"], by["Gutter 2026.07.16"]["job"]), ("ready", "date", self.hayes.pk))
        self.assertEqual(by["Re-roof 2026.02.10"]["job"], self.hayes_old.pk)
        self.assertEqual(by["General 2024.07.31 Panels"]["status"], "unmatched")
        made = qbo_import.apply(plan)
        self.assertEqual((made["jobs"], made["cents"]), (2, 1020050))
        self.hayes.refresh_from_db()
        self.assertEqual(self.hayes.qbo_cost_cents, 120050)
        qbo_import.apply(plan)                                          # again: replaced, not added
        self.hayes.refresh_from_db()
        self.assertEqual(self.hayes.qbo_cost_cents, 120050)

    def test_quickbooks_cost_replaces_tracked_cost_in_job_summary_and_profit_report(self):
        from .. import qbo_import, profit
        self.hayes.contract_total_cents = 150000
        self.hayes.hcp_id = "hcp-1"
        self.hayes.completed_at = date.today()
        self.hayes.save()
        self.assertNotIn(self.hayes.pk, [r["id"] for r in profit.build({"period": "all"})["rows"]])     # imported job, no costs known
        qbo_import.apply(qbo_import.make_plan(self.rows()[0], "jobcost"))
        self.hayes.refresh_from_db()
        s = self.hayes.cost_summary()
        self.assertEqual((s["total_cost_cents"], s["margin_cents"]), (120050, 29950))
        row = next(r for r in profit.build({"period": "all"})["rows"] if r["id"] == self.hayes.pk)
        self.assertEqual((row["cost"], row["margin"], row["qbo"]), (120050, 29950, True))

    def test_job_form_says_where_the_cost_came_from(self):
        from .. import qbo_import
        qbo_import.apply(qbo_import.make_plan(self.rows()[0], "jobcost"))
        from django.contrib import admin
        self.hayes.refresh_from_db()
        text = str(admin.site._registry[type(self.hayes)].cost_summary_display(self.hayes))
        self.assertIn("figure from QuickBooks", text)
        self.assertIn("$1,200.50", text)

    def test_page_reads_the_file_and_imports(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.boss)
        r = self.client.post(reverse("qbo_import"), {"mode": "jobcost", "report": SimpleUploadedFile("jp.csv", QBO_JOBCOST.encode())})
        self.assertContains(r, "jobs with a cost")
        self.assertContains(r, "Gutter 2026.07.16")
        r = self.client.post(reverse("qbo_import"), {"do": "import"}, follow=True)
        self.assertContains(r, "QuickBooks cost set on 2 jobs")


class QuickbooksJobDetailTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.j = self.job("scheduled", name="Pat Hayes", address="1 Oak St")
        self.j.contract_total_cents = 5693400
        self.j.save()

    def parse(self, text=QBO_DETAIL_REROOF):
        import io
        from .. import qbo_detail
        return qbo_detail.parse(io.StringIO(text, newline=""))

    def test_pieces_are_sorted_and_add_up_to_the_total(self):
        d = self.parse()
        self.assertEqual((d["subs"], d["materials"], d["labor"], d["fees"]), (1822500, 1265241, 114339, 187704))
        self.assertEqual(d["other"], 0)
        self.assertEqual(d["cost"], 3389784)
        self.assertEqual((d["revenue"], d["fee_revenue"]), (5693400, 170802))

    def test_anything_unexplained_lands_in_other(self):
        d = self.parse(QBO_DETAIL_REROOF.replace('"TOTAL",33897.84', '"TOTAL",34000.00'))
        self.assertEqual(d["other"], 10216)

    def test_wrong_file_is_explained(self):
        from .. import qbo_detail, qbo_import
        import io
        with self.assertRaises(qbo_import.QboFileError):
            qbo_detail.parse(io.StringIO(QBO_OPEN, newline=""))

    def save(self, counted=False):
        from ..models import BrandSettings
        BrandSettings.objects.update_or_create(pk=1, defaults={"card_fees_in_margin": counted})
        d = self.parse()
        self.j.qbo_cost_cents, self.j.qbo_detail = d["cost"], {k: d[k] for k in ("materials", "subs", "labor", "fees", "other", "revenue", "fee_revenue")}
        self.j.save()

    def test_card_fees_are_left_out_of_margin_unless_branding_says_to_count_them(self):
        self.save(counted=False)
        s = self.j.cost_summary()
        self.assertEqual(s["total_cost_cents"], 3389784 - 187704)
        self.assertEqual((s["materials_cents"], s["sub_labor_cents"], s["in_house_labor_cents"]), (1265241, 1822500, 114339))
        self.assertEqual(s["margin_cents"], 5693400 - (3389784 - 187704))
        self.save(counted=True)
        self.assertEqual(self.j.cost_summary()["total_cost_cents"], 3389784)

    def test_profit_report_uses_the_split_and_the_same_total(self):
        from .. import profit
        self.save()
        self.j.completed_at = date.today()
        self.j.save()
        row = next(r for r in profit.build({"period": "all"})["rows"] if r["id"] == self.j.pk)
        self.assertEqual((row["materials"], row["subs"], row["labor"], row["cost"]), (1265241, 1822500, 114339, 3389784 - 187704))

    def test_page_previews_then_saves_then_can_clear(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.boss)
        url = reverse("qbo_job_detail", args=[self.j.pk])
        r = self.client.post(url, {"report": SimpleUploadedFile("d.csv", QBO_DETAIL_REROOF.encode())})
        self.assertContains(r, "qbo-detail-preview")
        self.assertContains(r, "left out")
        self.j.refresh_from_db()
        self.assertIsNone(self.j.qbo_cost_cents)                      # a preview changes nothing
        r = self.client.post(url, {"do": "save"}, follow=True)
        self.assertContains(r, "Saved: this job")
        self.j.refresh_from_db()
        self.assertEqual((self.j.qbo_cost_cents, self.j.qbo_detail["subs"]), (3389784, 1822500))
        self.assertContains(self.client.get(reverse("job_overview", args=[self.j.pk])), "subcontractors $18,225.00")
        self.client.post(url, {"do": "clear"})
        self.j.refresh_from_db()
        self.assertIsNone(self.j.qbo_cost_cents)

    def test_only_people_who_see_costs_and_edit_jobs_may_use_it(self):
        from django.contrib.auth.models import Permission, User
        u = User.objects.create_user("viewer95", password="x", is_staff=True)
        u.groups.clear()
        u.user_permissions.add(Permission.objects.get(codename="view_job"))
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("qbo_job_detail", args=[self.j.pk])).status_code, 403)


class QuickbooksPurchaseImportTests(PipelineTestBase):
    def test_purchase_orders_become_delivered_material_orders_on_the_matched_job(self):
        import io
        from .. import qbo_import
        from ..models import MaterialOrder
        j = self.job("scheduled", name="Pat Customer")
        j.job_number = "5001"
        j.save()
        invoices, skipped = qbo_import.parse(io.StringIO(QBO_PO_SAMPLE), "purchases")
        self.assertEqual([i["number"] for i in invoices], ["PO-77", "B-9"])
        self.assertEqual(invoices[0]["vendor"], "ABC Supply")
        plan = qbo_import.make_plan(invoices, "purchases")
        self.assertEqual({r["number"]: r["status"] for r in plan}, {"PO-77": "ready", "B-9": "unmatched"})
        made = qbo_import.apply(plan)
        self.assertEqual((made["orders"], made["lines"]), (1, 2))
        order = MaterialOrder.objects.get(job=j)
        self.assertEqual(order.supplier.name, "ABC Supply")
        self.assertEqual(order.status, "placed")
        self.assertIsNone(order.delivery_date)
        self.assertEqual(sum(int(l.quantity * l.unit_cost_cents) for l in order.lines.all()), 92000)
        again = qbo_import.make_plan(invoices, "purchases")
        self.assertEqual({r["number"]: r["status"] for r in again}["PO-77"], "duplicate")

    def test_page_offers_both_report_kinds(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("qbo_import")), "Purchase orders and bills")


class QuickbooksEstimateImportTests(QuickbooksRealReportTests):
    """r99: the Estimates by Job report (one total per estimate, no lines, no status)."""
    def rows(self):
        import io
        from .. import qbo_import
        return qbo_import.parse_estimates(io.StringIO(QBO_ESTIMATES, newline=""))

    def plan(self):
        from .. import qbo_import
        return qbo_import.make_plan(self.rows()[0], "estimates")

    def unsell(self, job, when):
        """An unsold job: no price, no sold date, created on the date in the QuickBooks job name."""
        from django.utils import timezone
        from ..models import Job
        Job.objects.filter(pk=job.pk).update(sold_at=None, contract_total_cents=0,
                                             created_at=timezone.make_aware(__import__("datetime").datetime.combine(when, __import__("datetime").datetime.min.time())))

    def test_parse_reads_number_date_total_and_skips_zero(self):
        rows, skipped = self.rows()
        self.assertEqual([(r["number"], r["date"], r["total"]) for r in rows],
                         [("44001", "2026-07-16", 140000), ("44002", "2026-07-20", 150000), ("43001", "2026-02-12", 1400000)])
        self.assertEqual(rows[0]["customer"], "Hayes, Pat and Sam:Gutter 2026.07.16")
        self.assertEqual(skipped["estimates with no amount"], 1)

    def test_wrong_file_is_explained(self):
        import io
        from .. import qbo_import
        with self.assertRaises(qbo_import.QboFileError):
            qbo_import.parse_estimates(io.StringIO(QBO_REAL_INV, newline=""))

    def test_matches_by_customer_and_job_date(self):
        plan = self.plan()
        self.assertEqual({r["number"]: (r["status"], r["how"], r["job"]) for r in plan},
                         {"44001": ("ready", "date", self.hayes.pk), "44002": ("ready", "date", self.hayes.pk), "43001": ("ready", "date", self.hayes_old.pk)})

    def test_sold_job_accepts_the_estimate_equal_to_its_price_and_declines_the_others(self):
        from .. import qbo_import
        from ..models import Estimate
        self.hayes.contract_total_cents = 150000
        self.hayes.save()
        made = qbo_import.apply_estimates(self.plan(), today=date(2026, 10, 12))
        self.assertEqual((made["estimates"], made["accepted"], made["declined"]), (3, 1, 1))
        by = {e.source_ref: e for e in Estimate.objects.all()}
        self.assertEqual((by["44002"].status, by["44002"].accepted_total_cents, by["44002"].total_cents), ("accepted", 150000, 150000))
        self.assertEqual(by["44001"].status, "declined")
        self.assertEqual(by["44001"].declined_at.date(), date(2026, 7, 20))        # decided the day the winner was written
        self.assertEqual([by["44001"].version, by["44002"].version], [1, 2])
        self.assertEqual(by["44001"].lines.count(), 1)
        self.hayes.refresh_from_db()
        self.assertEqual((self.hayes.contract_total_cents, self.hayes.sold_at), (150000, date(2026, 7, 16)))   # the job itself is untouched

    def test_unsold_jobs_recent_is_waiting_old_is_no_answer(self):
        from .. import qbo_import
        from ..models import Estimate
        self.unsell(self.hayes, date(2026, 7, 16))
        self.unsell(self.hayes_old, date(2026, 2, 10))
        qbo_import.apply_estimates(self.plan(), today=date(2026, 8, 1))
        by = {e.source_ref: e for e in Estimate.objects.all()}
        self.assertEqual(by["44001"].status, "sent")          # 16 days old
        self.assertEqual(by["43001"].status, "no_answer")     # 170 days old
        self.assertEqual(by["44002"].status, "sent")

    def test_sold_job_with_no_matching_total_is_no_answer(self):
        from .. import qbo_import
        from ..models import Estimate
        self.hayes.contract_total_cents = 123400
        self.hayes.save()
        qbo_import.apply_estimates(self.plan(), today=date(2026, 7, 21))
        self.assertEqual(set(Estimate.objects.filter(job=self.hayes).values_list("status", flat=True)), {"no_answer"})

    def test_second_import_adds_nothing_and_later_versions_continue(self):
        from .. import qbo_import
        from ..models import Estimate
        qbo_import.apply_estimates(self.plan(), today=date(2026, 10, 12))
        again = qbo_import.apply_estimates(qbo_import.make_plan(self.rows()[0], "estimates"), today=date(2026, 10, 12))
        self.assertEqual(again.get("estimates", 0), 0)
        self.assertEqual(again["duplicates"], 3)
        self.assertEqual(Estimate.objects.count(), 3)

    def test_no_answer_estimates_are_not_counted_as_waiting(self):
        from .. import qbo_import, estimate_stats, followups
        from ..models import Estimate
        self.unsell(self.hayes, date(2026, 7, 16))
        self.unsell(self.hayes_old, date(2026, 2, 10))
        qbo_import.apply_estimates(self.plan(), today=date(2026, 8, 1))
        self.assertEqual(Estimate.objects.filter(status="no_answer").count(), 1)
        waiting = [r["estimate"].source_ref for r in followups.due(0)]
        self.assertEqual(sorted(waiting), ["44001", "44002"])
        self.assertNotIn("43001", waiting)
        self.assertEqual(estimate_stats.build()["out"]["n"], 2)            # the two recent proposals; the old one is not "out for an answer"

    def test_declined_ones_do_not_all_land_in_the_recent_win_rate(self):
        from .. import qbo_import, estimate_stats
        self.hayes_old.contract_total_cents = 1400000
        self.hayes_old.save()
        qbo_import.apply_estimates(self.plan(), today=date(2026, 10, 12))
        from ..models import Estimate
        e = Estimate.objects.get(source_ref="43001")
        self.assertEqual(estimate_stats._when(e).date(), date(2026, 2, 12))

    def test_page_shows_outcomes_and_imports(self):
        self.hayes.contract_total_cents = 150000
        self.hayes.save()
        self.client.force_login(self.boss)
        r = self.client.post(reverse("qbo_import"), {"mode": "estimates", "report": SimpleUploadedFile("est.csv", QBO_ESTIMATES.encode())})
        self.assertContains(r, "qbo-estimate-outcomes")
        self.assertContains(r, "44002")
        r = self.client.post(reverse("qbo_import"), {"do": "import"}, follow=True)
        self.assertContains(r, "3 estimates imported (1 accepted, 1 declined")

    def test_estimate_list_and_admin_still_open(self):
        from .. import qbo_import
        qbo_import.apply_estimates(self.plan(), today=date(2026, 10, 12))
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse("admin:core_estimate_changelist")).status_code, 200)
