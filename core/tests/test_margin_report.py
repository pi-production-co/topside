"""Tests: Quoted vs actual margin (accepted estimate against what the job really made)."""
# ruff: noqa
from datetime import date
from decimal import Decimal

from django.urls import reverse

from .. import margin_report, roles
from ..models import Employee, Estimate, EstimateLine, Job, MaterialOrder, MaterialOrderLine, Supplier
from .common import PhotoBase


class MarginTests(PhotoBase):
    def setUp(self):
        super().setUp()
        roles.ensure_groups()
        roles.sync_user(self.office, "office")
        Job.objects.all().delete()
        self.today = date(2026, 10, 16)
        self.ann = Employee.objects.create(name="Ann Rep", role="sales")

    def sold_job(self, price, est_cost, spend, name="A", rep=None, accept=True, complete=True):
        j = self.job("complete", name=name, address=name + " Rd", job_type="retail")
        Job.objects.filter(pk=j.pk).update(sold_at=date(2026, 5, 1), completed_at=date(2026, 6, 1) if complete else None,
                                           contract_total_cents=price, sales_rep=rep)
        j = Job.objects.get(pk=j.pk)
        e = Estimate.objects.create(job=j, version=1, status="accepted" if accept else "sent")
        EstimateLine.objects.create(estimate=e, description="Roof", quantity=Decimal(1), unit_price_cents=price, unit_cost_cents=est_cost)
        if spend:
            o = MaterialOrder.objects.create(job=j, supplier=Supplier.objects.create(name="S" + name), status="ordered")
            MaterialOrderLine.objects.create(order=o, description="m", quantity=Decimal(1), unit_cost_cents=spend)
        return j

    def test_quoted_and_actual_gap(self):
        self.sold_job(1000000, 600000, 700000, "A", self.ann)          # quoted 40%, actual 30%
        rep = margin_report.build({"period": "all"}, self.today)
        t = rep["total"]
        self.assertEqual((t["sold_pct"], t["final_pct"], t["gap_pts"], t["gap_money"]), (40.0, 30.0, -10.0, -100000))
        self.assertEqual((t["slipped"], t["beat"], t["compared"]), (1, 0, 1))
        self.assertEqual(rep["by_rep"][0]["name"], "Ann Rep")

    def test_flags_and_scope(self):
        self.sold_job(1000000, 600000, 700000, "A")
        self.sold_job(500000, 300000, 100000, "B", accept=False)                  # never accepted
        self.sold_job(500000, 0, 100000, "C")                                     # estimate carried no costs
        self.sold_job(800000, 500000, 200000, "D", complete=False)
        rep = margin_report.build({"period": "all"}, self.today)
        self.assertEqual(len(rep["rows"]), 3)                                     # finished only: D left out
        self.assertEqual(rep["total"]["compared"], 1)
        self.assertEqual((rep["total"]["no_estimate"], rep["total"]["no_est_cost"]), (1, 1))
        self.assertEqual(len(margin_report.build({"period": "all", "scope": "all"}, self.today)["rows"]), 4)

    def test_page_csv_and_access(self):
        self.sold_job(1000000, 600000, 700000, "A")
        self.client.force_login(self.office)
        r = self.client.get(reverse("margin_report"), {"period": "all"})
        self.assertContains(r, "Quoted vs actual margin")
        self.assertContains(r, "-10.0")
        csv = self.client.get(reverse("margin_report"), {"period": "all", "format": "csv"})
        self.assertIn("Quoted price", csv.content.decode())
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(reverse("margin_report")).status_code, 403)
