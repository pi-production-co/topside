from django.urls import reverse

from core.models import Estimate, EstimateLine
from .common import DashboardBase


class PaperEstimateTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.job_ = self.job("estimate", "Avery Alder", "12 Oak St")
        self.est = Estimate.objects.create(job=self.job_, version=1)
        self.l1 = EstimateLine.objects.create(estimate=self.est, description="Tear-off", quantity=2, unit_price_cents=10000, unit_cost_cents=6000)
        self.client.force_login(self.boss)
        self.url = reverse("admin:core_estimate_change", args=[self.est.pk])

    def data(self, **extra):
        d = {
            "job": self.job_.pk, "version": 1, "tier": "single", "status": "draft", "tax_rate": "0.0000", "notes": "",
            "sent_at_0": "", "sent_at_1": "", "accepted_at_0": "", "accepted_at_1": "",
            "lines-TOTAL_FORMS": 1, "lines-INITIAL_FORMS": 1, "lines-MIN_NUM_FORMS": 0, "lines-MAX_NUM_FORMS": 1000,
            "lines-0-id": self.l1.pk, "lines-0-estimate": self.est.pk, "lines-0-price_book_item": "", "lines-0-description": "Tear-off",
            "lines-0-quantity": "2", "lines-0-unit_price_cents": "100.00", "lines-0-unit_cost_cents": "60.00", "lines-0-sort_order": 0,
            "_continue": "1",
        }
        d.update(extra)
        return d

    def test_page_looks_like_the_estimate(self):
        html = self.client.get(self.url).content.decode()
        for want in ("ESTIMATE", "Prepared for", "Job site", "Avery Alder", "12 Oak St", "pp-sheet", "Add a line", "Customer signature", "Our cost"):
            self.assertIn(want, html)

    def test_add_page_opens(self):
        self.assertEqual(self.client.get(reverse("admin:core_estimate_add")).status_code, 200)

    def test_saving_adds_changes_and_removes_lines(self):
        d = self.data(**{"lines-TOTAL_FORMS": 2, "lines-1-id": "", "lines-1-estimate": self.est.pk, "lines-1-description": "Ridge vent", "lines-1-quantity": "1",
                         "lines-1-unit_price_cents": "50.00", "lines-1-unit_cost_cents": "20.00", "lines-1-sort_order": 1, "lines-1-price_book_item": ""})
        self.assertEqual(self.client.post(self.url, d).status_code, 302)
        self.assertEqual(self.est.lines.count(), 2)
        self.assertEqual(self.est.total_cents, 25000)
        self.assertEqual(self.client.post(self.url, self.data(**{"lines-0-DELETE": "on"})).status_code, 302)
        self.assertEqual(list(self.est.lines.values_list("description", flat=True)), ["Ridge vent"])

    def test_people_who_cannot_see_costs_do_not_wipe_them(self):
        u = self.limited_user("view_estimate", "change_estimate", "view_job", "view_estimateline", "change_estimateline", "add_estimateline", "delete_estimateline")
        self.client.force_login(u)
        html = self.client.get(self.url).content.decode()
        self.assertNotIn("Our cost", html)
        d = self.data(**{"lines-0-unit_price_cents": "120.00"})
        self.client.post(self.url, d)
        self.l1.refresh_from_db()
        self.assertEqual(self.l1.unit_price_cents, 12000)
        self.assertEqual(self.l1.unit_cost_cents, 6000)
