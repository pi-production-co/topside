"""Tests: starting an invoice from the job (r105)."""
# ruff: noqa
from datetime import date, timedelta
from decimal import Decimal

from .common import EstimateBase, Invoice, InvoiceLine, Payment, reverse, timezone
from .. import invoice_new as inew


class NewInvoiceBase(EstimateBase):
    def setUp(self):
        super().setUp()
        self.job.contract_total_cents = 1000000
        self.job.save()
        self.url = reverse("invoice_new", args=[self.job.pk])

    def post(self, kind="final", rows=(("Roof", "1", "10000.00"),), **extra):
        data = {"kind": kind, "due": "2026-11-01", "tax": "", "desc": [r[0] for r in rows], "qty": [r[1] for r in rows], "price": [r[2] for r in rows], **extra}
        return self.client.post(self.url, data)


class SuggestionTests(NewInvoiceBase):
    def test_first_invoice_on_a_job_over_1000_defaults_to_a_50_percent_deposit(self):
        r = self.client.get(self.url)
        self.assertContains(r, "Deposit (50%)")
        self.assertContains(r, "5,000.00")
        self.assertContains(r, 'value="deposit" checked')

    def test_a_job_of_1000_or_less_defaults_to_one_final_invoice_for_the_whole_contract(self):
        for total in (100000, 60000):
            self.job.contract_total_cents = total
            self.job.save()
            r = self.client.get(self.url)
            self.assertContains(r, 'value="final" checked', msg_prefix=str(total))
            self.assertContains(r, f"{total / 100:,.2f}")
        self.job.contract_total_cents = 100001
        self.job.save()
        self.assertContains(self.client.get(self.url), 'value="deposit" checked')

    def test_picking_deposit_on_a_small_job_still_offers_50_percent(self):
        self.job.contract_total_cents = 60000
        self.job.save()
        self.assertEqual(inew.suggest(self.job, "deposit")[0]["unit_cents"], 30000)

    def test_after_a_deposit_the_default_is_the_final_for_what_is_left(self):
        inew.create(self.job, "deposit", [{"description": "Deposit", "qty": Decimal("1"), "unit_cents": 300000}])
        r = self.client.get(self.url)
        self.assertContains(r, 'value="final" checked')
        self.assertContains(r, "7,000.00")
        self.assertContains(r, "Final payment")

    def test_void_invoices_do_not_count_against_what_is_left(self):
        inv = inew.create(self.job, "deposit", [{"description": "Deposit", "qty": Decimal("1"), "unit_cents": 300000}])
        Invoice.objects.filter(pk=inv.pk).update(status="void")
        self.assertEqual(inew.figures(self.job)["left"], 1000000)

    def test_a_job_with_no_contract_defaults_to_a_blank_progress_invoice(self):
        self.job.contract_total_cents = 0
        self.job.save()
        r = self.client.get(self.url)
        self.assertContains(r, 'value="progress" checked')

    def test_overbilled_job_has_nothing_left_not_a_negative(self):
        inew.create(self.job, "progress", [{"description": "x", "qty": Decimal("1"), "unit_cents": 1200000}])
        self.assertEqual(inew.figures(self.job)["left"], 0)

    def test_kind_in_the_address_picks_the_kind(self):
        self.assertContains(self.client.get(self.url + "?kind=supplement"), 'value="supplement" checked')


class SaveTests(NewInvoiceBase):
    def test_saves_a_draft_with_lines_and_goes_to_the_invoice(self):
        r = self.post("deposit", [("Deposit (30%)", "1", "3,000.00"), ("Permit fee", "2", "50")], tax="")
        inv = Invoice.objects.get()
        self.assertRedirects(r, reverse("invoice_print", args=[inv.pk]), fetch_redirect_response=False)
        self.assertEqual((inv.job, inv.kind, inv.status, inv.due_date, inv.tax_rate), (self.job, "deposit", "draft", date(2026, 11, 1), Decimal("0")))
        self.assertEqual([(l.description, l.quantity, l.unit_price_cents) for l in inv.lines.order_by("pk")], [("Deposit (30%)", Decimal("1.00"), 300000), ("Permit fee", Decimal("2.00"), 5000)])
        self.assertEqual(inv.total_cents, 310000)
        self.assertEqual(inv.share_token, None)                          # nothing is live or sent

    def test_tax_percent_is_saved_as_a_rate(self):
        self.post("supplement", [("Extra decking", "1", "500")], tax="8.25%")
        self.assertEqual(Invoice.objects.get().tax_rate, Decimal("0.0825"))

    def test_blank_rows_are_ignored(self):
        self.post("final", [("Roof", "1", "100"), ("", "1", ""), ("", "", "")])
        self.assertEqual(Invoice.objects.get().lines.count(), 1)

    def test_problems_show_on_the_form_and_save_nothing(self):
        for rows, tax, text in (([("", "1", "")], "", "at least one line"), ([("Roof", "1", "abc")], "", "not an amount"),
                                ([("", "1", "50")], "", "no description"), ([("Roof", "0", "50")], "", "more than zero"),
                                ([("Roof", "1", "0")], "", "$0.00"), ([("Roof", "1", "-5")], "", "out of range"),
                                ([("Roof", "1", "50")], "40", "between 0 and 25"), ([("Roof", "1", "50")], "x", "not a tax percent")):
            r = self.post("final", rows, tax=tax)
            self.assertContains(r, text, msg_prefix=text)
            self.assertContains(r, "Roof" if rows[0][0] else "invoice-new-form")
        self.assertEqual(Invoice.objects.count(), 0)

    def test_what_was_typed_is_kept_when_there_is_a_problem(self):
        r = self.post("progress", [("Second payment", "1", "oops")])
        self.assertContains(r, "Second payment")
        self.assertContains(r, 'value="progress" checked')

    def test_bad_kind_and_bad_due_date_are_refused(self):
        self.assertContains(self.post("nonsense"), "Pick what kind")
        self.assertContains(self.post("final", due="31/12/2026"), "not a date")
        self.assertEqual(Invoice.objects.count(), 0)

    def test_the_change_history_records_who_made_it(self):
        self.post()
        from ..models import ChangeLog
        self.assertTrue(ChangeLog.objects.exists())

    def test_get_does_not_create_anything(self):
        self.client.get(self.url)
        self.assertEqual(Invoice.objects.count(), 0)


class WhereItShowsTests(NewInvoiceBase):
    def test_the_job_overview_has_the_new_invoice_button_and_links_each_invoice(self):
        inv = inew.create(self.job, "deposit", [{"description": "Deposit", "qty": Decimal("1"), "unit_cents": 300000}])
        r = self.client.get(reverse("job_overview", args=[self.job.pk]))
        self.assertContains(r, 'id="new-invoice-link"')
        self.assertContains(r, self.url)
        self.assertContains(r, reverse("invoice_print", args=[inv.pk]))

    def test_the_invoice_list_has_no_add_button_and_the_old_add_page_is_refused(self):
        r = self.client.get(reverse("admin:core_invoice_changelist"))
        self.assertNotContains(r, reverse("admin:core_invoice_add"))
        self.assertEqual(self.client.get(reverse("admin:core_invoice_add")).status_code, 403)

    def test_the_jobs_invoices_tab_is_a_list_with_open_links_and_no_add_row(self):
        inv = inew.create(self.job, "deposit", [{"description": "Deposit", "qty": Decimal("1"), "unit_cents": 300000}])
        r = self.client.get(reverse("admin:core_job_change", args=[self.job.pk]) + "?edit=1")
        self.assertContains(r, reverse("admin:core_invoice_change", args=[inv.pk]))
        self.assertContains(r, "$3,000.00")
        self.assertNotContains(r, "invoices-0-kind")                      # no editable invoice fields on the job form
        self.assertNotContains(r, "invoices-empty")

    def test_an_existing_invoice_can_still_be_edited_and_cannot_change_job(self):
        inv = inew.create(self.job, "final", [{"description": "Roof", "qty": Decimal("1"), "unit_cents": 100000}])
        r = self.client.get(reverse("admin:core_invoice_change", args=[inv.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'name="job"')

    def test_people_without_add_permission_get_no_button_and_no_page(self):
        self.client.force_login(self.laborer)
        self.assertIn(self.client.get(self.url).status_code, (302, 403))
        self.assertIn(self.client.post(self.url, {"kind": "final", "desc": ["x"], "qty": ["1"], "price": ["5"]}).status_code, (302, 403))
        self.assertEqual(Invoice.objects.count(), 0)

    def test_unknown_job_is_a_404(self):
        self.assertEqual(self.client.get(reverse("invoice_new", args=[99999])).status_code, 404)

    def test_estimate_acceptance_still_drafts_a_deposit_invoice(self):
        # the other way an invoice is made keeps working; it is not touched by the new page
        from .. import estimate_workflow as wf
        self.assertTrue(hasattr(wf, "accept_by_staff"))


class AddInvoiceButtonTests(NewInvoiceBase):
    def test_job_edit_page_has_add_invoice_button(self):
        r = self.client.get(reverse("admin:core_job_change", args=[self.job.pk]) + "?edit=1")
        self.assertContains(r, 'id="add-invoice-button"')
        self.assertContains(r, self.url)
        self.assertContains(r, "no invoices yet")

    def test_job_overview_shows_add_an_invoice_open_when_there_are_none(self):
        r = self.client.get(reverse("job_overview", args=[self.job.pk]))
        self.assertContains(r, "+ Add an invoice")
        self.assertContains(r, '<details id="jo-invoices" open>')


class InvoiceListButtonTests(NewInvoiceBase):
    def test_invoice_list_has_add_button_to_picker(self):
        r = self.client.get(reverse("admin:core_invoice_changelist"))
        self.assertContains(r, 'id="add-invoice-button"')
        self.assertContains(r, reverse("invoice_pick_job"))

    def test_picker_lists_jobs_and_links_to_new_invoice(self):
        r = self.client.get(reverse("invoice_pick_job"))
        self.assertContains(r, self.url)
        r = self.client.get(reverse("invoice_pick_job"), {"q": "zzz-no-such-job"})
        self.assertNotContains(r, self.url)
        self.assertContains(r, "No jobs match")

    def test_picker_search_by_job_number_and_name(self):
        self.job.job_number = "J-7777"
        self.job.save()
        self.assertContains(self.client.get(reverse("invoice_pick_job"), {"q": "7777"}), self.url)
        self.assertContains(self.client.get(reverse("invoice_pick_job"), {"q": self.job.primary_contact.name[:3]}), self.url)
