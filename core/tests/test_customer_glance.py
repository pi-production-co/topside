"""Tests: the customer page's summary, section tabs and Needs attention list (r375)."""
# ruff: noqa
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone

from datetime import date

from .. import job_status as js
from ..models import Communication, Employee, Invoice, InvoiceLine, Payment, Task
from .common import PipelineTestBase


class GlanceBase(PipelineTestBase):
    def setUp(self):                                    # the same customer as test_customers_search.CustomerPageTests, without re-running its tests
        super().setUp()
        self.client.force_login(self.boss)
        self.j = self.job("contracted", name="Hayes", address="12 Oak St", contract_total_cents=1000000, sold_at=date(2026, 9, 1))
        self.contact = self.j.primary_contact

    def invoice(self, job, cents_, paid=0, status="sent"):
        inv = Invoice.objects.create(job=job, kind="final", status=status)
        InvoiceLine.objects.create(invoice=inv, description="Roof", quantity=1, unit_price_cents=cents_)
        if paid:
            Payment.objects.create(invoice=inv, method="check", amount_cents=paid, received_at=date(2026, 9, 5))
        return inv

    def page(self):
        return self.client.get(reverse("customer_page", args=[self.contact.pk])).content.decode()

    def item(self, html, key):
        start = html.find(f'id="cp-att-{key}"')
        return html[start:html.find("</li>\n", start)] if start >= 0 else ""

    def viewer(self, *extra):
        u = get_user_model().objects.create_user("viewer", "v@example.com", "pw", is_staff=True)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=["view_contact", "view_job", "view_property", "view_scheduleentry", "view_note", *extra]))
        self.client.force_login(u)
        return u


class Summary(GlanceBase):
    def test_open_jobs_people_and_plain_states(self):
        self.j.project_manager = Employee.objects.create(name="Pat Nolan", role="office")
        self.j.save()
        html = self.page()
        self.assertIn('id="cp-sum-jobs"', html)
        self.assertIn(reverse("job_overview", args=[self.j.pk]), html)
        self.assertIn("<b>Pat Nolan</b> <span class=\"sm\">project manager</span>", html)
        self.assertIn("No visit scheduled", html)
        self.assertIn("Nothing logged", html)

    def test_balance_with_overdue_count_and_last_contact(self):
        inv = self.invoice(self.j, 600000, paid=250000)
        inv.due_date = timezone.localdate() - timedelta(days=5)
        inv.save()
        Communication.objects.create(job=self.j, contact=self.contact, channel="sms", direction="in", body="hi", sent_at=timezone.now())
        html = self.page()
        self.assertIn("<b>$3,500.00</b>", html)
        self.assertIn('<span class="cp-flag bad">1 overdue</span>', html)
        self.assertNotIn("Nothing logged", html)

    def test_tabs(self):
        html = self.page()
        self.assertIn('<a href="#cp-overview" class="on" aria-current="page">Overview</a>', html)
        self.assertIn('<a href="#invoices-card">Invoices', html)
        self.viewer()
        html = self.page()
        self.assertNotIn('href="#invoices-card"', html)
        self.assertNotIn(">Details</a>", html)                            # Details is the edit form: only for people who may edit


class Attention(GlanceBase):
    def test_all_clear(self):
        self.assertIn("Nothing needs attention right now.", self.page())

    def test_overdue_invoices_are_counted_with_each_listed(self):
        a, b = self.invoice(self.j, 100000), self.invoice(self.j, 50000)
        for inv, days in ((a, 3), (b, 10)):
            inv.due_date = timezone.localdate() - timedelta(days=days)
            inv.save()
        html = self.page()
        it = self.item(html, "overdue")
        self.assertIn("2 invoices overdue", it)
        self.assertIn("$1,500.00", it)
        self.assertIn("up to 10 days late", it)
        self.assertIn(reverse("invoice_print", args=[a.pk]), it)
        self.assertIn('href="#invoices-card">See invoices', it)
        self.assertEqual(self.item(html, "balance"), "")                 # said once

    def test_a_balance_not_yet_due_is_a_check_not_a_blocker(self):
        self.invoice(self.j, 100000)
        it = self.item(self.page(), "balance")
        self.assertIn("Balance outstanding", it)
        self.assertIn('class="cp-tag warn"', it)

    def test_a_job_with_trouble_links_to_it(self):
        js.place_hold(self.j, "customer", note="Picking a color", user=self.boss)
        Task.objects.create(job=self.j, title="Call back", due_on=timezone.localdate() - timedelta(days=1))
        it = self.item(self.page(), f"job-{self.j.pk}")
        self.assertIn(f"{self.j.job_number}: Waiting on customer: Picking a color", it)
        self.assertIn("1 overdue task", it)
        self.assertIn(reverse("job_overview", args=[self.j.pk]) + '">Open job', it)

    def test_a_closed_job_is_left_out(self):
        lost = self.job("lost", name="Hayes", address="12 Oak St")
        Task.objects.create(job=lost, title="Old", due_on=timezone.localdate() - timedelta(days=1))
        self.assertEqual(self.item(self.page(), f"job-{lost.pk}"), "")

    def test_without_invoice_permission_nothing_links_to_invoices(self):
        inv = self.invoice(self.j, 100000)
        inv.due_date = timezone.localdate() - timedelta(days=2)
        inv.save()
        self.viewer()
        it = self.item(self.page(), "overdue")
        self.assertIn("Invoice overdue", it)                             # the money tiles already showed the balance to this login
        self.assertNotIn("invoice_print", it)
        self.assertNotIn(reverse("invoice_print", args=[inv.pk]), it)
        self.assertNotIn("See invoices", it)
