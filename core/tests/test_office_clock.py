"""Tests: hourly office staff clock in and out from the dashboard (r372)."""
import json
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from core import myday, payroll_hours
from core.models import Employee, TimeEntry
from core.tests.common import DashboardBase


class OfficeClockTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.emp = Employee.objects.create(name="Olive Office", role="office", user=self.boss, uses_time_clock=True)

    def clock(self, **body):
        return self.client.post(reverse("myday_clock"), json.dumps(body), content_type="application/json")

    def test_the_dashboard_card_clocks_in_and_out_as_office_time(self):
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, 'id="db-clock"')
        self.assertContains(page, 'data-clock="in"')
        self.assertContains(page, 'aria-live="polite"')                       # the second tap to clock out is announced
        self.assertTrue(self.clock(action="in", activity="office").json()["ok"])
        entry = TimeEntry.objects.get(employee=self.emp)
        self.assertEqual((entry.activity, entry.job_id, entry.where), ("office", None, "Office"))
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "Clocked in</b> since")
        self.assertContains(page, 'data-clock="out"')
        self.assertTrue(self.clock(action="out", break_minutes=0).json()["ok"])
        self.assertIsNotNone(TimeEntry.objects.get(pk=entry.pk).clock_out)

    def test_only_people_ticked_for_the_time_clock_get_the_card(self):
        Employee.objects.filter(pk=self.emp.pk).update(uses_time_clock=False)
        self.assertNotContains(self.client.get(reverse("dashboard")), 'id="db-clock"')
        self.assertIsNone(myday.office_clock(None))                            # a login with no employee record

    def test_office_hours_have_their_own_column_in_payroll(self):
        start = timezone.now() - timedelta(hours=3)
        TimeEntry.objects.create(employee=self.emp, activity="office", clock_in=start, clock_out=start + timedelta(hours=2))
        rep = payroll_hours.build(payroll_hours.week_start(timezone.localdate(start)))
        row = next(r for r in rep["rows"] if r["id"] == self.emp.pk)
        self.assertEqual(row["kinds"]["office"], 2)
        self.assertIn("Office", payroll_hours.to_csv(rep).splitlines()[0])
        self.assertContains(self.client.get(reverse("payroll_hours")), "<th>Office</th>")
