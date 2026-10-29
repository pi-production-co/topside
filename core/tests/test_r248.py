"""Tests: the lead funnel on the Lead sources page (r248)."""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from .. import leads
from ..models import Contact, Estimate, Prospect
from .common import DashboardBase


class Funnel(DashboardBase):
    def setUp(self):
        super().setUp()
        S = Prospect.Status
        Prospect.objects.create(name="New one")
        Prospect.objects.create(name="Called", first_contact_at=timezone.now())
        Prospect.objects.create(name="Qual", status=S.QUALIFIED)
        Prospect.objects.create(name="Nope", status=S.NOT_A_FIT)
        self.c = Contact.objects.create(name="Won Cust")
        Prospect.objects.create(name="Won", status=S.CONVERTED, converted_contact=self.c)
        j = self.job("lead", "Won roof", "1 Main")
        j.primary_contact = self.c
        j.sold_at = timezone.now()
        j.save()
        Estimate.objects.create(job=j, status="sent")

    def test_counts(self):
        out, not_fit = leads.funnel(timezone.localdate() - timedelta(days=1), timezone.localdate())
        got = {s["label"]: s["count"] for s in out}
        self.assertEqual(got, {"New leads": 5, "Reached or worked": 4, "Qualified": 2, "Became customers": 1, "Estimate sent": 1, "Sold": 1})
        self.assertEqual(not_fit, 1)
        self.assertEqual(out[1]["pct_of_first"], 80)
        self.assertEqual(out[2]["pct_of_prev"], 50)

    def test_empty_period(self):
        out, _ = leads.funnel(timezone.localdate() - timedelta(days=900), timezone.localdate() - timedelta(days=800))
        self.assertEqual([s["count"] for s in out], [0] * 6)

    def test_page_shows_funnel(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("lead_sources"))
        self.assertContains(r, "Lead funnel")
        self.assertContains(r, "Became customers")
