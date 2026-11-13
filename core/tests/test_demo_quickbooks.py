"""Tests: the QuickBooks demo data and sample files (demo copy only)."""
# ruff: noqa
import io

from django.test import override_settings
from django.urls import reverse

from .common import DashboardBase, date
from .. import qbo_import, qbo_detail
from ..demo import qbo as demo_qbo
from ..models import Job, MaterialOrder, StageDefinition


class DemoQuickbooksTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.s["in_progress"] = StageDefinition.objects.create(key="in_progress", label="In progress", applies_to="both", sort_order=20)
        self.paid = [self.job("paid", name=f"Cust{i} Person{i}", address=f"{i} Oak St") for i in range(9)]
        for n, j in enumerate(self.paid):
            j.contract_total_cents = 1000000 + n * 100000
            j.sold_at = date(2026, 1, 1 + n)
            j.completed_at = date(2026, 2, 1 + n)
            j.save()
        self.active = self.job("in_progress", name="Dana Active", address="5 Elm St")
        self.active.contract_total_cents = 800000
        self.active.save()
        self.sched = [self.job("scheduled", name=f"Sam Sched{i}", address=f"{i} Pine St") for i in range(2)]
        for j in self.sched:
            j.contract_total_cents = 900000
            j.sold_at = date(2026, 9, 1)
            j.save()

    def test_costs_go_on_finished_jobs_but_the_newest_are_held_back_and_a_rerun_adds_nothing(self):
        costed, orders = demo_qbo.add_quickbooks()
        self.assertEqual((costed, orders), (3, 1))
        held = demo_qbo._held_back()
        self.assertEqual(len(held), 6)
        self.assertTrue(all(Job.objects.get(pk=j.pk).qbo_cost_cents is None for j in held))
        self.assertEqual(demo_qbo.add_quickbooks(), (0, 0))
        po = MaterialOrder.objects.get(job=self.active)
        self.assertEqual(po.status, "placed")
        self.assertTrue(po.lines.filter(unit_cost_cents=0).exists())                # unpriced lines, as in QuickBooks
        split = [Job.objects.get(pk=j.pk) for j in self.paid[:3] if Job.objects.get(pk=j.pk).qbo_detail]
        self.assertTrue(split)
        j = split[0]
        self.assertEqual(j.qbo_cost_cents, sum(j.qbo_detail[k] for k in ("materials", "subs", "labor", "fees", "other")))

    def test_every_sample_file_reads_and_matches_the_demo_jobs(self):
        inv, _ = qbo_import.parse(io.StringIO(demo_qbo.sample_invoices(), newline=""), "invoices")
        owed, info = qbo_import.parse_open(io.StringIO(demo_qbo.sample_open_invoices(), newline=""))
        plan = qbo_import.make_plan(inv)
        qbo_import.apply_open(plan, owed)
        s = qbo_import.summarize(plan)
        self.assertEqual(s["invoices"], 2)
        self.assertEqual((s.get("unpaid_n"), s.get("partly_n")), (1, 1))
        rows, _ = qbo_import.parse_jobcost(io.StringIO(demo_qbo.sample_job_costs(), newline=""))
        self.assertEqual(qbo_import.summarize(qbo_import.make_plan(rows, "jobcost"))["ready_date"], 6)
        d = qbo_detail.parse(io.StringIO(demo_qbo.sample_job_detail(), newline=""))
        self.assertEqual(d["other"], 0)
        self.assertEqual(d["cost"], d["materials"] + d["subs"] + d["labor"] + d["fees"])
        po, _ = qbo_import.parse(io.StringIO(demo_qbo.sample_purchase_orders(), newline=""), "purchases")
        self.assertEqual(qbo_import.summarize(qbo_import.make_plan(po, "purchases"))["ready_date"], 2)

    def test_downloads_exist_only_on_a_demo_copy(self):
        self.client.force_login(self.boss)
        with override_settings(DEMO_MODE=False):
            self.assertEqual(self.client.get(reverse("qbo_sample", args=["invoices"])).status_code, 404)
            self.assertNotContains(self.client.get(reverse("qbo_import")), "qbo-demo-samples")
        with override_settings(DEMO_MODE=True):
            r = self.client.get(reverse("qbo_sample", args=["invoices"]))
            self.assertEqual((r.status_code, r["Content-Type"].split(";")[0]), (200, "text/csv"))
            self.assertEqual(self.client.get(reverse("qbo_sample", args=["nope"])).status_code, 404)
            self.assertContains(self.client.get(reverse("qbo_import")), "qbo-demo-samples")
