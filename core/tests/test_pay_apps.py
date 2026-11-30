"""Tests: AIA-style progress billing (r107)."""
# ruff: noqa
from datetime import date
from decimal import Decimal

from .common import BROWSER, Estimate, EstimateBase, EstimateLine, Invoice, InvoiceLine, Payment, reverse, timezone
from .. import pay_apps as pa
from ..models import PayAppLine, SovLine


def D(x):
    return int(Decimal(str(x)) * 100)


class PayAppBase(EstimateBase):
    """A $100,000 job: tear-off $20,000, shingles $50,000, flashing $30,000, 10% retainage."""
    def setUp(self):
        super().setUp()
        self.job.contract_total_cents = D(100000)
        self.job.save()
        pa.save_setup(self.job, Decimal("10.0"), [{"description": "Tear-off", "scheduled_cents": D(20000)}, {"description": "Shingles", "scheduled_cents": D(50000)},
                                                  {"description": "Flashing", "scheduled_cents": D(30000)}])
        self.tear, self.shingles, self.flash = list(self.job.sov_lines.all())

    def claims(self, tear=(0, 0), shingles=(0, 0), flash=(0, 0)):
        return {self.tear.pk: (D(tear[0]), D(tear[1])), self.shingles.pk: (D(shingles[0]), D(shingles[1])), self.flash.pk: (D(flash[0]), D(flash[1]))}

    def make(self, release=False, **kw):
        return pa.create(self.job, self.claims(**kw), release, date(2026, 10, 31), date(2026, 11, 30))

    def send(self, inv):
        Invoice.objects.filter(pk=inv.pk).update(status="sent", sent_at=timezone.now())
        return Invoice.objects.get(pk=inv.pk)


class MathTests(PayAppBase):
    def test_first_application_holds_retainage(self):
        inv = self.make(tear=(20000, 0), shingles=(10000, 0))
        g = inv.app_data["g702"]
        self.assertEqual((g["original"], g["changes"], g["contract_to_date"]), (D(100000), 0, D(100000)))
        self.assertEqual((g["completed"], g["retainage"], g["earned"], g["previous"], g["due"], g["balance_to_finish"]), (D(30000), D(3000), D(27000), 0, D(27000), D(73000)))
        self.assertEqual((inv.kind, inv.status, inv.application_no, inv.total_cents, inv.lines.count(), inv.tax_rate), ("progress", "draft", 1, D(27000), 1, 0))
        self.assertIn("Application for Payment No. 1, work completed through October 31, 2026 (less 10% retainage)", inv.lines.get().description)

    def test_later_applications_bill_only_the_new_work(self):
        self.send(self.make(tear=(20000, 0), shingles=(10000, 0)))
        two = self.make(shingles=(25000, 0))
        g = two.app_data["g702"]
        self.assertEqual((g["completed"], g["retainage"], g["previous"], g["due"]), (D(55000), D(5500), D(27000), D(22500)))
        row = next(l for l in two.app_data["lines"] if l["sov"] == self.shingles.pk)
        self.assertEqual((row["previous"], row["work"], row["total"], row["pct"], row["balance"]), (D(10000), D(25000), D(35000), "70.0", D(15000)))

    def test_stored_materials_count_toward_completed_but_not_as_previous_work(self):
        self.send(self.make(tear=(20000, 0), shingles=(10000, 0)))
        self.send(self.make(shingles=(25000, 0)))
        three = self.make(flash=(0, 6000))
        self.assertEqual(three.app_data["g702"]["completed"], D(61000))
        self.assertEqual(three.app_data["g702"]["due"], D(5400))
        self.assertEqual(sum(l["previous"] for l in three.app_data["lines"]), D(55000))          # the stored $6,000 is not "previous work" yet
        self.send(three)
        four = self.make(shingles=(15000, 0), flash=(30000, 0), release=True)                      # installed: stored becomes work; retainage released
        g = four.app_data["g702"]
        self.assertEqual((g["completed"], g["retainage"], g["earned"], g["previous"], g["due"], g["balance_to_finish"]), (D(100000), 0, D(100000), D(54900), D(45100), 0))
        self.assertEqual(four.app_data["lines"][2]["pct"], "100.0")
        self.assertIn("retainage released", four.lines.get().description)

    def test_all_applications_add_up_to_the_contract_when_released(self):
        apps = [self.send(self.make(tear=(20000, 0), shingles=(10000, 0)))]
        apps.append(self.send(self.make(shingles=(40000, 0))))
        apps.append(self.send(self.make(flash=(30000, 0), release=True)))
        self.assertEqual(sum(a.total_cents for a in apps), D(100000))

    def test_odd_cents_round_and_still_reconcile(self):
        self.job.retainage_pct = Decimal("7.5")
        self.job.save()
        one = self.make(tear=(333.33, 0), shingles=(1000.01, 0))
        g = one.app_data["g702"]
        self.assertEqual(g["retainage"], int((Decimal(g["completed"]) * Decimal("0.075")).quantize(Decimal(1), rounding="ROUND_HALF_UP")))
        self.assertEqual(g["completed"] - g["retainage"] - g["previous"], g["due"])
        self.assertEqual(one.total_cents, g["due"])

    def test_zero_retainage(self):
        self.job.retainage_pct = Decimal("0")
        self.job.save()
        inv = self.make(tear=(20000, 0))
        self.assertEqual(inv.total_cents, D(20000))
        self.assertNotIn("retainage", inv.lines.get().description)


class RuleTests(PayAppBase):
    def test_cannot_claim_more_than_an_item_is_worth(self):
        self.send(self.make(shingles=(35000, 0)))
        with self.assertRaisesMessage(pa.PayAppError, "more than its scheduled value"):
            self.make(shingles=(16000, 0))
        with self.assertRaises(pa.PayAppError):
            self.make(shingles=(10000, 6000))                                                      # work plus stored together

    def test_nothing_new_is_refused(self):
        with self.assertRaisesMessage(pa.PayAppError, "nothing new to bill"):
            self.make()
        self.send(self.make(tear=(20000, 0)))
        with self.assertRaisesMessage(pa.PayAppError, "nothing new to bill"):
            self.make()

    def test_only_one_draft_at_a_time(self):
        self.make(tear=(1000, 0))
        with self.assertRaisesMessage(pa.PayAppError, "already a draft"):
            self.make(tear=(2000, 0))
        self.assertEqual(Invoice.objects.count(), 1)

    def test_two_people_at_the_same_moment_do_not_both_get_number_one(self):
        """r368: the second waits for the job, then sees the first one's draft instead of making a second No. 1."""
        from unittest import mock
        real, theirs = pa._hold_job, []

        def colleague_finishes_first(job):
            with mock.patch.object(pa, "_hold_job", real):
                theirs.append(self.make(tear=(1000, 0)))      # their application is saved while this one waits for the job
            real(job)

        with mock.patch.object(pa, "_hold_job", colleague_finishes_first):
            with self.assertRaisesMessage(pa.PayAppError, "already a draft"):
                self.make(tear=(2000, 0))
        # Theirs was No. 1 and this one was refused. (In this one-connection test theirs ran inside this one's transaction, so the refusal
        # rolled it back too; with two real connections it would already have been committed.)
        self.assertEqual([i.application_no for i in theirs], [1])
        self.assertFalse(Invoice.objects.filter(application_no__gt=1).exists())

    def test_a_voided_application_frees_its_number_and_its_work(self):
        one = self.make(tear=(20000, 0))
        Invoice.objects.filter(pk=one.pk).update(status="void")
        again = self.make(tear=(20000, 0))
        self.assertEqual((again.application_no, again.app_data["g702"]["previous"], again.app_data["lines"][0]["previous"]), (1, 0, 0))

    def test_saved_figures_never_change_afterwards(self):
        one = self.send(self.make(tear=(20000, 0)))
        before = Invoice.objects.get(pk=one.pk).app_data
        pa.save_setup(self.job, Decimal("5"), None, [{"description": "Extra decking", "scheduled_cents": D(5000)}])
        self.assertEqual(Invoice.objects.get(pk=one.pk).app_data, before)
        self.assertEqual(pa.display(Invoice.objects.get(pk=one.pk))["g702"]["contract_to_date"], "100,000.00")

    def test_change_orders_raise_the_contract_to_date(self):
        self.send(self.make(tear=(20000, 0)))
        pa.save_setup(self.job, Decimal("10"), None, [{"description": "Extra decking", "scheduled_cents": D(5000)}])
        two = self.make(shingles=(5000, 0))
        g = two.app_data["g702"]
        self.assertEqual((g["original"], g["changes"], g["contract_to_date"]), (D(100000), D(5000), D(105000)))
        self.assertTrue(two.app_data["lines"][-1]["change_order"])
        self.assertEqual(two.app_data["lines"][-1]["scheduled"], D(5000))

    def test_original_items_are_locked_once_billed_but_open_before(self):
        pa.save_setup(self.job, Decimal("10"), [{"description": "Whole roof", "scheduled_cents": D(100000)}])        # fine: nothing billed
        self.assertEqual([s.description for s in self.job.sov_lines.all()], ["Whole roof"])
        item = self.job.sov_lines.get()
        pa.create(self.job, {item.pk: (D(10000), 0)}, False, date(2026, 10, 1))
        with self.assertRaisesMessage(pa.PayAppError, "cannot change"):
            pa.save_setup(self.job, Decimal("10"), [{"description": "x", "scheduled_cents": 100}])

    def test_resetting_up_after_voiding_everything_works(self):
        one = self.make(tear=(20000, 0))
        Invoice.objects.filter(pk=one.pk).update(status="void")
        pa.save_setup(self.job, Decimal("10"), [{"description": "Whole roof", "scheduled_cents": D(100000)}])
        self.assertEqual(self.job.sov_lines.count(), 1)

    def test_parsing(self):
        self.assertEqual(pa.parse_pct("10%"), Decimal("10.0"))
        for bad in ("x", "30", "-1"):
            with self.assertRaises(pa.PayAppError):
                pa.parse_pct(bad)
        with self.assertRaises(pa.PayAppError):
            pa.parse_items(["Roof"], ["abc"])
        with self.assertRaises(pa.PayAppError):
            pa.parse_items(["Roof"], ["0"])
        with self.assertRaises(pa.PayAppError):
            pa.parse_items([""], ["50"])
        self.assertEqual(pa.parse_items(["Roof", "", "Gutters"], ["1,000.50", "", "200"]), [{"description": "Roof", "scheduled_cents": 100050}, {"description": "Gutters", "scheduled_cents": 20000}])


class SuggestionTests(EstimateBase):
    def test_items_come_from_the_accepted_estimate_scaled_to_the_contract(self):
        Estimate.objects.filter(pk=self.est.pk).update(status="accepted", accepted_at=timezone.now())
        self.job.contract_total_cents = self.est.total_cents
        self.job.save()
        items = pa.suggest_items(self.job)
        self.assertEqual([i["description"] for i in items], ["Architectural shingles", "Pipe boots"])
        self.assertEqual(sum(i["scheduled_cents"] for i in items), self.est.total_cents)         # the estimate total includes tax; the items add up to it exactly

    def test_without_an_estimate_it_is_one_item(self):
        self.job.contract_total_cents = D(5000)
        self.job.save()
        self.assertEqual(pa.suggest_items(self.job), [{"description": "Contract work", "scheduled_cents": D(5000)}])


class PageTests(PayAppBase):
    def test_new_invoice_page_offers_progress_billing(self):
        r = self.client.get(reverse("invoice_new", args=[self.job.pk]))
        self.assertContains(r, 'id="invoice-new-progress"')
        self.assertContains(r, reverse("pay_app_new", args=[self.job.pk]))

    def test_a_job_without_setup_is_sent_to_setup(self):
        other = self.job.__class__.objects.create(site=self.job.site, primary_contact=self.contact, stage=self.job.stage, contract_total_cents=D(9000))
        r = self.client.get(reverse("pay_app_new", args=[other.pk]))
        self.assertRedirects(r, reverse("progress_setup", args=[other.pk]), fetch_redirect_response=False)
        self.assertContains(self.client.get(reverse("invoice_new", args=[other.pk])), reverse("progress_setup", args=[other.pk]))

    def test_setup_page_prefills_and_saves(self):
        other = self.job.__class__.objects.create(site=self.job.site, primary_contact=self.contact, stage=self.job.stage, contract_total_cents=D(9000))
        r = self.client.get(reverse("progress_setup", args=[other.pk]))
        self.assertContains(r, "Contract work")
        r = self.client.post(reverse("progress_setup", args=[other.pk]), {"retainage": "5", "desc": ["Roof", "Gutters"], "amount": ["8000", "1000"], "co_desc": [""], "co_amount": [""]})
        self.assertRedirects(r, reverse("pay_app_new", args=[other.pk]), fetch_redirect_response=False)
        other.refresh_from_db()
        self.assertEqual((other.retainage_pct, other.sov_lines.count()), (Decimal("5.0"), 2))

    def test_setup_problems_are_shown(self):
        r = self.client.post(reverse("progress_setup", args=[self.job.pk]), {"retainage": "50", "desc": ["Roof"], "amount": ["100"], "co_desc": [""], "co_amount": [""]})
        self.assertContains(r, "between 0 and 25")
        r = self.client.post(reverse("progress_setup", args=[self.job.pk]), {"retainage": "10", "desc": [""], "amount": [""], "co_desc": [""], "co_amount": [""]})
        self.assertContains(r, "at least one work item")

    def test_making_an_application_from_the_page(self):
        data = {"period_to": "2026-10-31", "due": "2026-11-30"}
        for s in (self.tear, self.shingles, self.flash):
            data[f"work_{s.pk}"], data[f"stored_{s.pk}"] = ("20,000.00" if s == self.tear else ""), ""
        r = self.client.post(reverse("pay_app_new", args=[self.job.pk]), data)
        inv = Invoice.objects.get()
        self.assertRedirects(r, reverse("invoice_print", args=[inv.pk]), fetch_redirect_response=False)
        self.assertEqual((inv.total_cents, inv.application_no, inv.due_date, inv.period_to), (D(18000), 1, date(2026, 11, 30), date(2026, 10, 31)))

    def test_problems_on_the_application_form_keep_what_was_typed(self):
        data = {"period_to": "2026-10-31", "due": "", f"work_{self.tear.pk}": "25,000"}
        r = self.client.post(reverse("pay_app_new", args=[self.job.pk]), data)
        self.assertContains(r, "more than its scheduled value")
        self.assertContains(r, "25,000")
        self.assertEqual(Invoice.objects.count(), 0)

    def test_a_draft_blocks_another_and_points_to_it(self):
        inv = self.make(tear=(1000, 0))
        r = self.client.get(reverse("pay_app_new", args=[self.job.pk]))
        self.assertContains(r, 'id="pay-app-draft"')
        self.assertNotContains(r, 'id="pay-app-form"')
        self.client.post(reverse("pay_app_new", args=[self.job.pk]), {"period_to": "2026-10-31", f"work_{self.tear.pk}": "5"})
        self.assertEqual(Invoice.objects.count(), 1)

    def test_next_application_starts_from_previous_stored_materials(self):
        self.send(self.make(flash=(0, 6000)))
        r = self.client.get(reverse("pay_app_new", args=[self.job.pk]))
        self.assertContains(r, 'value="6,000.00"')

    def test_invoice_page_and_customer_page_show_the_figures(self):
        inv = self.send(self.make(tear=(20000, 0), shingles=(10000, 0)))
        page = self.client.get(reverse("invoice_print", args=[inv.pk]))
        for text in ('id="pay-application"', "Application for Payment No. 1", "Current payment due", "27,000.00", "3,000.00", "Continuation sheet", "Shingles", "Retainage (10% of line 4)"):
            self.assertContains(page, text, msg_prefix=text)
        from .. import invoice_share as ish
        ish.make_live(Invoice.objects.get(pk=inv.pk))
        public = self.client_class().get(reverse("invoice_public", args=[Invoice.objects.get(pk=inv.pk).share_token]), **BROWSER)
        self.assertContains(public, 'id="pay-application"')
        self.assertContains(public, "Balance to finish")
        self.assertContains(public, "$27,000.00")

    def test_ordinary_invoices_have_no_application_block(self):
        inv = Invoice.objects.create(job=self.job, kind="final", status="sent", sent_at=timezone.now())
        InvoiceLine.objects.create(invoice=inv, description="x", quantity=1, unit_price_cents=100)
        self.assertNotContains(self.client.get(reverse("invoice_print", args=[inv.pk])), 'id="pay-application"')

    def test_cost_never_appears(self):
        from ..models import Job
        Job.objects.filter(pk=self.job.pk).update(qbo_cost_cents=7654321)
        inv = self.send(self.make(tear=(20000, 0)))
        self.assertNotContains(self.client.get(reverse("invoice_print", args=[inv.pk])), "76,543")

    def test_overview_links_to_the_next_application(self):
        r = self.client.get(reverse("job_overview", args=[self.job.pk]))
        self.assertContains(r, 'id="new-pay-app-link"')

    def test_payments_work_like_any_invoice(self):
        inv = self.send(self.make(tear=(20000, 0)))
        Payment.objects.create(invoice=inv, method="check", amount_cents=D(10000), received_at=date(2026, 11, 1))
        self.assertEqual(Invoice.objects.get(pk=inv.pk).balance_cents, D(8000))

    def test_people_without_invoice_rights_are_refused(self):
        self.client.force_login(self.laborer)
        for name in ("progress_setup", "pay_app_new"):
            self.assertIn(self.client.get(reverse(name, args=[self.job.pk])).status_code, (302, 403))
            self.assertIn(self.client.post(reverse(name, args=[self.job.pk]), {}).status_code, (302, 403))
        self.assertEqual(Invoice.objects.count(), 0)


class EditDraftTests(PayAppBase):
    def test_a_draft_changes_in_place_and_keeps_its_number(self):
        self.send(self.make(tear=(20000, 0)))
        two = self.make(shingles=(10000, 0))
        self.assertEqual(two.app_data["g702"]["previous"], D(18000))
        again = pa.update(two, self.claims(shingles=(20000, 0), flash=(0, 3000)), False, date(2026, 11, 15), date(2026, 12, 15))
        self.assertEqual((again.pk, again.application_no, again.status, again.period_to, again.due_date), (two.pk, 2, "draft", date(2026, 11, 15), date(2026, 12, 15)))
        g = again.app_data["g702"]
        self.assertEqual((g["previous"], g["completed"], g["retainage"], g["due"]), (D(18000), D(43000), D(4300), D(20700)))     # earlier application counted once; itself never
        self.assertEqual(again.lines.count(), 1)
        self.assertEqual((again.total_cents, again.lines.get().description[:35]), (D(20700), "Application for Payment No. 2, work"))
        self.assertEqual({(l.sov_line_id, l.work_cents, l.stored_cents) for l in again.app_lines.all()}, {(self.shingles.pk, D(20000), 0), (self.flash.pk, 0, D(3000))})

    def test_editing_the_only_application_does_not_count_itself_as_previous(self):
        one = self.make(tear=(10000, 0))
        again = pa.update(one, self.claims(tear=(15000, 0)), False, date(2026, 10, 31), None)
        self.assertEqual((again.app_data["g702"]["previous"], again.app_data["lines"][0]["previous"], again.total_cents), (0, 0, D(13500)))

    def test_release_can_be_switched_on_while_editing(self):
        one = self.make(tear=(20000, 0))
        again = pa.update(one, self.claims(tear=(20000, 0)), True, date(2026, 10, 31), None)
        self.assertEqual((again.total_cents, again.app_data["released"]), (D(20000), True))

    def test_the_same_rules_apply_when_editing(self):
        one = self.make(tear=(1000, 0))
        with self.assertRaisesMessage(pa.PayAppError, "more than its scheduled value"):
            pa.update(one, self.claims(tear=(25000, 0)), False, date(2026, 10, 31), None)
        with self.assertRaisesMessage(pa.PayAppError, "nothing new"):
            pa.update(one, self.claims(), False, date(2026, 10, 31), None)
        self.assertEqual(Invoice.objects.get(pk=one.pk).total_cents, D(900))                    # a refused edit changes nothing

    def test_a_sent_application_cannot_be_edited(self):
        sent = self.send(self.make(tear=(1000, 0)))
        self.assertFalse(pa.can_edit(sent))
        with self.assertRaisesMessage(pa.PayAppError, "void it"):
            pa.update(sent, self.claims(tear=(2000, 0)), False, date(2026, 10, 31), None)

    def test_the_edit_page_shows_the_saved_figures_and_saves_changes(self):
        one = self.make(tear=(1234.5, 0), flash=(0, 500))
        url = reverse("pay_app_edit", args=[one.pk])
        r = self.client.get(url)
        self.assertContains(r, "Edit application for payment No. 1")
        self.assertContains(r, 'value="1,234.50"')
        self.assertContains(r, 'value="500.00"')
        self.assertContains(r, 'value="2026-10-31"')
        data = {"period_to": "2026-11-05", "due": "2026-12-01", f"work_{self.tear.pk}": "2,000.00", f"stored_{self.flash.pk}": ""}
        r = self.client.post(url, data, follow=True)
        self.assertContains(r, "Application No. 1 updated")
        one.refresh_from_db()
        self.assertEqual((one.total_cents, one.period_to, Invoice.objects.count()), (D(1800), date(2026, 11, 5), 1))

    def test_edit_problems_keep_what_was_typed(self):
        one = self.make(tear=(1000, 0))
        r = self.client.post(reverse("pay_app_edit", args=[one.pk]), {"period_to": "2026-10-31", f"work_{self.tear.pk}": "99,999"})
        self.assertContains(r, "more than its scheduled value")
        self.assertContains(r, "99,999")
        self.assertEqual(Invoice.objects.get(pk=one.pk).total_cents, D(900))

    def test_a_sent_application_sends_you_back_with_a_message(self):
        sent = self.send(self.make(tear=(1000, 0)))
        r = self.client.get(reverse("pay_app_edit", args=[sent.pk]), follow=True)
        self.assertRedirects(r, reverse("invoice_print", args=[sent.pk]))
        self.assertContains(r, "Only a draft application can be changed")

    def test_the_edit_link_shows_only_on_a_draft_application(self):
        one = self.make(tear=(1000, 0))
        self.assertContains(self.client.get(reverse("invoice_print", args=[one.pk])), 'id="edit-application-link"')
        self.send(one)
        self.assertNotContains(self.client.get(reverse("invoice_print", args=[one.pk])), 'id="edit-application-link"')
        plain = Invoice.objects.create(job=self.job, kind="final")
        self.assertNotContains(self.client.get(reverse("invoice_print", args=[plain.pk])), 'id="edit-application-link"')

    def test_the_draft_notice_offers_edit_instead_of_only_void(self):
        one = self.make(tear=(1000, 0))
        self.assertContains(self.client.get(reverse("pay_app_new", args=[self.job.pk])), reverse("pay_app_edit", args=[one.pk]))

    def test_the_general_invoice_form_cannot_change_an_applications_amount(self):
        one = self.make(tear=(1000, 0))
        r = self.client.get(reverse("admin:core_invoice_change", args=[one.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'name="lines-0-unit_price_cents"')
        self.assertNotContains(r, 'name="tax_rate"')
        plain = Invoice.objects.create(job=self.job, kind="final")
        self.assertContains(self.client.get(reverse("admin:core_invoice_change", args=[plain.pk])), 'name="tax_rate"')

    def test_edit_needs_permission(self):
        one = self.make(tear=(1000, 0))
        self.client.force_login(self.laborer)
        self.assertIn(self.client.get(reverse("pay_app_edit", args=[one.pk])).status_code, (302, 403))
        self.assertIn(self.client.post(reverse("pay_app_edit", args=[one.pk]), {f"work_{self.tear.pk}": "5"}).status_code, (302, 403))
        self.assertEqual(Invoice.objects.get(pk=one.pk).total_cents, D(900))
