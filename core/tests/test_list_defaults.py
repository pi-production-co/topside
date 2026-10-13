"""Tests: lists start on active records, Invoices shows the customer and payment state, and 'Core' is gone from headings (r115)."""
# ruff: noqa
from django.apps import apps
from django.urls import reverse

from .common import EstimateBase, Invoice, InvoiceLine, Payment, StageDefinition, Job, Contact, Property, Estimate, EstimateLine
from ..models import Estimate as Est


class JobsListTests(EstimateBase):
    def setUp(self):
        super().setUp()
        self.lost_stage = StageDefinition.objects.create(key="lost", label="Lost / dead", sort_order=99)
        c = Contact.objects.create(name="Dead Lead", phone="501-555-0111")
        site = Property.objects.create(contact=c, address="9 Gone Ln", city="Cabot", state="AR", zip_code="72023")
        self.dead = Job.objects.create(site=site, primary_contact=c, stage=self.lost_stage)
        self.url = reverse("admin:core_job_changelist")

    def test_plain_list_hides_lost_jobs(self):
        r = self.client.get(self.url)
        self.assertContains(r, "12 Oak St")
        self.assertNotContains(r, "9 Gone Ln")

    def test_all_jobs_choice_brings_them_back(self):
        r = self.client.get(self.url, {"show": "all"})
        self.assertContains(r, "9 Gone Ln")
        self.assertContains(r, "12 Oak St")

    def test_a_search_finds_lost_jobs_too(self):
        self.assertContains(self.client.get(self.url, {"q": "Gone"}), "9 Gone Ln")

    def test_filtering_on_the_lost_stage_shows_them(self):
        self.assertContains(self.client.get(self.url, {"stage__id__exact": self.lost_stage.pk}), "9 Gone Ln")

    def test_the_show_choices_are_on_the_page(self):
        r = self.client.get(self.url)
        self.assertContains(r, "Active jobs (hides lost)")
        self.assertContains(r, "All jobs")

    def test_other_filters_keep_lost_jobs_hidden(self):
        self.assertNotContains(self.client.get(self.url, {"job_type__exact": "retail"}), "9 Gone Ln")


class EstimatesListTests(EstimateBase):
    def setUp(self):
        super().setUp()
        self.declined = Est.objects.create(job=self.job, version=2, status="declined", notes="old no")
        self.noans = Est.objects.create(job=self.job, version=3, status="no_answer")
        self.url = reverse("admin:core_estimate_changelist")

    def rows(self, **q):
        r = self.client.get(self.url, q)
        return r, r.content.decode()

    def test_plain_list_hides_declined_and_no_answer(self):
        r, html = self.rows()
        self.assertContains(r, f"{self.est.pk}/change/")
        self.assertNotIn(f"/{self.declined.pk}/change/", html)
        self.assertNotIn(f"/{self.noans.pk}/change/", html)

    def test_all_estimates_choice_shows_everything(self):
        r, html = self.rows(show="all")
        for e in (self.est, self.declined, self.noans):
            self.assertIn(f"/{e.pk}/change/", html)

    def test_status_filter_shows_declined(self):
        _, html = self.rows(status__exact="declined")
        self.assertIn(f"/{self.declined.pk}/change/", html)

    def test_search_shows_everything(self):
        _, html = self.rows(q="Pat")
        self.assertIn(f"/{self.declined.pk}/change/", html)


class InvoiceListTests(EstimateBase):
    def make(self, amount, status="sent", paid=0):
        inv = Invoice.objects.create(job=self.job, kind="final", status=status)
        InvoiceLine.objects.create(invoice=inv, description="Roof", quantity=1, unit_price_cents=amount)
        if paid:
            Payment.objects.create(invoice=inv, method="check", amount_cents=paid, received_at="2026-10-01")
        return inv

    def test_customer_and_payment_columns(self):
        unpaid, part, full, draft = self.make(1000), self.make(1000, paid=400), self.make(1000, paid=1000), self.make(1000, status="draft")
        r = self.client.get(reverse("admin:core_invoice_changelist"))
        self.assertContains(r, "Pat Customer")
        html = r.content.decode()
        for word in ("Unpaid", "Part paid", "Paid"):
            self.assertIn(f">{word}<", html.replace("\n", "").replace("  ", ""), word) if False else self.assertIn(word, html)

    def test_payment_state_text(self):
        from ..admin import InvoiceAdmin
        from django.contrib import admin as dj_admin
        a = InvoiceAdmin(Invoice, dj_admin.site)
        self.assertEqual(a.payment(self.make(1000)), "Unpaid")
        self.assertEqual(a.payment(self.make(1000, paid=1)), "Part paid")
        self.assertEqual(a.payment(self.make(1000, paid=1000)), "Paid")
        self.assertEqual(a.payment(self.make(1000, status="draft")), "-")
        self.assertEqual(a.payment(self.make(1000, status="void")), "-")

    def test_newest_first(self):
        first, second = self.make(1000), self.make(2000)
        ids = list(self.client.get(reverse("admin:core_invoice_changelist")).context["cl"].result_list.values_list("pk", flat=True))
        self.assertEqual(ids[:2], [second.pk, first.pk])


class CoreNameTests(EstimateBase):
    def test_app_is_called_records(self):
        self.assertEqual(apps.get_app_config("core").verbose_name, "Records")
        r = self.client.get(reverse("admin:core_job_changelist"))
        self.assertNotContains(r, ">Core<")
        self.assertContains(r, "Records")
