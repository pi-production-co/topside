"""Tests: speed fixes (Add sub work order form, list pages that ran a query per row, cached stats) and the new-prospect page crash."""
from datetime import timedelta

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core import estimate_stats, followups, job_people, lead_score
from core.models import Contact, Employee, Estimate, Prospect, SubWorkOrder, Subcontractor
from core.tests.common import DashboardBase


def queries(client, url):
    with CaptureQueriesContext(connection) as ctx:
        r = client.get(url)
    assert r.status_code == 200, (url, r.status_code)
    return len(ctx.captured_queries)


class Base(DashboardBase):
    def jobs(self, n, start=0):
        return [self.job("estimate", name=f"Customer {start + i}", address=f"{start + i} Main St") for i in range(n)]


class FormsDoNotListEveryJobTests(Base):
    def test_new_prospect_page_opens(self):
        self.assertEqual(self.client.get(reverse("admin:core_prospect_add")).status_code, 200)       # r226's timeline link used to crash it
        p = Prospect.objects.create(name="Ann", phone="501-555-0101")
        self.assertContains(self.client.get(reverse("admin:core_prospect_change", args=[p.pk])), "See the full timeline")

    def test_sub_work_order_form_has_a_job_search_not_a_job_list(self):
        self.jobs(5)
        html = self.client.get(reverse("admin:core_subworkorder_add")).content.decode()
        self.assertIn("admin-autocomplete", html)
        self.assertNotIn("Customer 3", html)                         # no <option> per job
        self.assertEqual(queries(self.client, reverse("admin:core_subworkorder_add")), queries(self.client, reverse("admin:core_subworkorder_add")))

    def test_form_cost_does_not_grow_with_the_number_of_jobs(self):
        self.jobs(3)
        self.client.get(reverse("admin:core_subworkorder_add"))              # warm up once: the first request in a fresh process does one-off cache queries
        a = queries(self.client, reverse("admin:core_subworkorder_add"))
        self.jobs(30, start=10)
        self.assertEqual(queries(self.client, reverse("admin:core_subworkorder_add")), a)
        for name in ("core_inspection_add", "core_changeorder_add", "core_note_add", "core_communication_add", "core_warranty_add", "core_permit_add", "core_jobfile_add", "core_property_add"):
            self.assertLess(queries(self.client, reverse(f"admin:{name}")), 25, name)

    def test_sub_work_order_still_saves_and_lists(self):
        j = self.jobs(1)[0]
        sub = Subcontractor.objects.create(company="Crew Co", default_rate_per_square_cents=5000)
        w = SubWorkOrder.objects.create(job=j, subcontractor=sub, scope="Tear-off", agreed_squares=10)
        self.assertEqual(self.client.get(reverse("admin:core_subworkorder_changelist")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:core_subworkorder_change", args=[w.pk])).status_code, 200)


class ListPagesDoNotQueryPerRowTests(Base):
    def make(self, n, start=0):
        for j in self.jobs(n, start):
            self.invoice(j, 100000, paid=20000)
            Estimate.objects.create(job=j, version=1, status="sent", sent_at=timezone.now() - timedelta(days=9))

    def test_invoice_estimate_and_job_lists(self):
        self.make(3)
        urls = [reverse("admin:core_invoice_changelist"), reverse("admin:core_estimate_changelist"), reverse("admin:core_job_changelist"), reverse("follow_ups")]
        first = [queries(self.client, u) for u in urls]
        self.make(12, start=10)
        again = [queries(self.client, u) for u in urls]
        for a, b in zip(first, again):
            self.assertLessEqual(b, a)             # more rows, no more queries

    def test_unpaid_and_reviews_pages(self):
        self.make(3)
        a = queries(self.client, reverse("unpaid_invoices"))
        self.make(10, start=10)
        self.assertEqual(queries(self.client, reverse("unpaid_invoices")), a)

    def test_invoice_balance_is_the_same_with_and_without_prefetch(self):
        j = self.jobs(1)[0]
        inv = self.invoice(j, 100000, paid=25000)
        from core.models import Invoice
        plain = Invoice.objects.get(pk=inv.pk)
        loaded = Invoice.objects.prefetch_related("lines", "payments", "credits").get(pk=inv.pk)
        self.assertEqual((plain.paid_cents, plain.credit_cents, plain.balance_cents), (loaded.paid_cents, loaded.credit_cents, loaded.balance_cents))
        self.assertEqual(loaded.paid_cents, 25000)


class SameAnswersAsBeforeTests(Base):
    def test_attention_counts_match_the_full_list(self):
        emp = Employee.objects.create(name="Est", active=True)
        a, b, c = self.jobs(3)
        a.sales_rep = emp
        a.save()                         # a has an estimator; b and c do not
        c.sold_at = timezone.localdate()
        c.save()                         # c is sold with no project manager as well
        rows = job_people.gaps()
        count, names = job_people.attention_counts()
        self.assertEqual(count, len(rows))
        self.assertEqual(names, [r["job"].primary_contact.name for r in rows])
        self.assertEqual(rows[0]["job"].pk, c.pk)

    def test_followups_only_look_at_proposals_waiting_past_the_cutoff(self):
        old, fresh, done = self.jobs(3)
        now = timezone.now()
        Estimate.objects.create(job=old, version=1, status="sent", sent_at=now - timedelta(days=10))
        Estimate.objects.create(job=fresh, version=1, status="sent", sent_at=now - timedelta(days=1))
        Estimate.objects.create(job=done, version=1, status="sent", sent_at=now - timedelta(days=10))
        Estimate.objects.create(job=done, version=1, tier="good", status="accepted", sent_at=now - timedelta(days=10))
        rows = followups.due(days=5)
        self.assertEqual([r["job"].pk for r in rows], [old.pk])

    def test_estimate_stats_cache_shows_new_estimates_at_once(self):
        j = self.jobs(1)[0]
        self.assertEqual(estimate_stats.build_cached()["out"]["n"], 0)
        Estimate.objects.create(job=j, version=1, status="sent", sent_at=timezone.now())
        self.assertEqual(estimate_stats.build_cached()["out"]["n"], 1)

    def test_customer_phone_cache_follows_customers(self):
        p = Prospect.objects.create(name="Ann", phone="501-555-0188")
        lead_score.reset()
        self.assertFalse(lead_score.score(p)["reasons"] and any("customer" in r[0].lower() for r in lead_score.score(p)["reasons"]))
        Contact.objects.create(name="Old Customer", phone="(501) 555-0188")
        self.assertTrue(any("customer" in r[0].lower() for r in lead_score.score(p)["reasons"]))
