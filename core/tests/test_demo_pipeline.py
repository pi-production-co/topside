"""Tests: demo sales history, prospects and saved reports (demo copy only)."""
# ruff: noqa
from datetime import date, timedelta
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from .. import report_builder as rb, sales_report
from ..demo import pipeline as demo_pipeline
from ..models import Employee, Job, Prospect, SavedReport
from .common import PhotoBase


class DemoPipeline(PhotoBase):
    def setUp(self):
        super().setUp()
        Employee.objects.get_or_create(name="Dana Whitfield", defaults={"role": "sales"})
        for j in Job.objects.all():
            Job.objects.filter(pk=j.pk).update(sold_at=date.today() - timedelta(days=30), contract_total_cents=900000, sales_rep=Employee.objects.get(name="Dana Whitfield"), lead_source="Referral")

    def test_history_prospects_reports_and_rerun(self):
        today = date.today()
        n = demo_pipeline.add_history(today)
        self.assertGreater(n, 50)
        self.assertEqual(demo_pipeline.add_history(today), 0)                    # twice changes nothing
        years = [today.year, today.year - 1, today.year - 2]
        r = sales_report.build("rep", years=years, today=today)
        self.assertTrue(all(r["totals"][y]["leads"] > 0 for y in years))
        self.assertLess(r["totals"][years[1]]["lead_rate"], 100)
        self.assertGreater(demo_pipeline.add_prospects(today), 15)
        self.assertEqual(demo_pipeline.add_prospects(today), 0)
        conv = Prospect.objects.filter(status="converted")
        self.assertTrue(conv.exists() and all(p.converted_contact_id for p in conv))
        out = rb.build(rb.clean({"subject": ["prospects"], "group": ["source"]}))
        self.assertTrue(any(g["converted"] for g in out["groups"]))
        self.assertEqual(demo_pipeline.add_saved_reports(), 4)
        self.assertEqual(demo_pipeline.add_saved_reports(), 0)
        self.assertTrue(SavedReport.objects.filter(shared=True).count() == 4)

    def test_command_refuses_outside_demo(self):
        with self.assertRaises(CommandError):
            call_command("demo_add_pipeline", stdout=StringIO())
        with override_settings(DEMO_MODE=True):
            call_command("demo_add_pipeline", stdout=StringIO())
