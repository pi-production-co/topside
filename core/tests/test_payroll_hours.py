"""Tests: shop / travel / training time on the clock, and the weekly payroll hours report."""
# ruff: noqa
import json
from datetime import datetime, timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from .. import myday, payroll_hours, roles
from ..models import TimeEntry
from .common import PhotoBase


def at(day, hour, minute=0):
    return timezone.make_aware(datetime(day.year, day.month, day.day, hour, minute))


class HoursBase(PhotoBase):
    def setUp(self):
        super().setUp()
        roles.ensure_groups()
        roles.sync_user(self.office, "office")
        self.monday = payroll_hours.week_start(timezone.localdate() - timedelta(days=14))

    def entry(self, emp, day, h_in, h_out, job=True, activity="job", brk=0, approved=False):
        t = TimeEntry.objects.create(employee=emp, job=self.job1 if job else None, activity=activity, clock_in=at(day, h_in), clock_out=at(day, h_out), break_minutes=brk)
        if approved:
            t.approved_at = timezone.now()
            t.save()
        return t


class ClockTests(HoursBase):
    def test_clocking_in_on_shop_time_needs_no_job_and_blocks_a_second_clock_in(self):
        res = myday.clock_in(self.al, None, activity="shop")
        self.assertIsNone(res["entry"].job)
        self.assertEqual(res["entry"].activity, "shop")
        self.assertIn("Shop / yard", res["summary"])
        with self.assertRaises(myday.ClockError):
            myday.clock_in(self.al, self.job1.pk)
        out = myday.clock_out(self.al, 0)
        self.assertIn("Shop / yard", out["summary"])

    def test_job_clock_in_still_needs_a_job_and_bad_kind_is_refused(self):
        with self.assertRaises(myday.ClockError):
            myday.clock_in(self.al, None)
        with self.assertRaises(myday.ClockError):
            myday.clock_in(self.al, None, activity="lunch")

    def test_database_keeps_job_and_activity_consistent(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            TimeEntry.objects.create(employee=self.al, job=None, activity="job", clock_in=at(self.monday, 8), clock_out=at(self.monday, 9))
        with self.assertRaises(IntegrityError), transaction.atomic():
            TimeEntry.objects.create(employee=self.al, job=self.job1, activity="shop", clock_in=at(self.monday, 8), clock_out=at(self.monday, 9))

    def test_my_day_and_field_mode_show_the_buttons_and_the_clock_endpoint_works(self):
        self.client.force_login(self.al_user)
        for name in ("myday", "field_mode"):
            self.assertContains(self.client.get(reverse(name)), 'data-activity="travel"')
        r = self.client.post(reverse("myday_clock"), json.dumps({"action": "in", "activity": "training"}), content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(TimeEntry.objects.get().activity, "training")
        page = self.client.get(reverse("myday"))
        self.assertContains(page, "Training")

    def test_shop_time_is_not_job_cost_and_dashboard_lists_it(self):
        t = self.entry(self.al, self.monday, 8, 10, job=False, activity="shop")
        self.assertEqual(self.job1.time_entries.count(), 0)
        myday.clock_in(self.bo, None, activity="travel")
        self.assertEqual(myday.clocked_in_now()[0]["job"], "Travel")


class ReportTests(HoursBase):
    def test_report_splits_job_and_other_time_and_flags_overtime(self):
        d = self.monday
        self.entry(self.al, d, 7, 15, brk=30, approved=True)                      # 7.5 on a job
        self.entry(self.al, d, 15, 17, job=False, activity="travel")             # 2 travel
        for i in range(1, 5):
            self.entry(self.al, d + timedelta(days=i), 7, 17, approved=True)      # 4 x 10 on a job
        rep = payroll_hours.build(d)
        row = rep["rows"][0]
        self.assertEqual(row["kinds"]["job"], Decimal("47.5"))
        self.assertEqual(row["kinds"]["travel"], Decimal(2))
        self.assertEqual(row["total"], Decimal("49.5"))
        self.assertEqual(row["overtime"], Decimal("9.5"))
        self.assertEqual(row["unapproved"], 1)                                     # the travel entry
        self.assertEqual(row["days"][0], Decimal("9.5"))

    def test_open_entries_are_flagged_not_counted_and_other_weeks_are_left_out(self):
        TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=at(self.monday, 8))
        self.entry(self.bo, self.monday - timedelta(days=7), 8, 10)
        rep = payroll_hours.build(self.monday)
        self.assertEqual([r["name"] for r in rep["rows"]], ["Al Laborer"])
        self.assertEqual(rep["rows"][0]["open"], 1)
        self.assertEqual(rep["rows"][0]["total"], 0)

    def test_page_and_csv_for_the_office_but_not_crew(self):
        self.entry(self.al, self.monday, 8, 12, job=False, activity="shop")
        url = reverse("payroll_hours") + f"?week={self.monday.isoformat()}"
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get(reverse("payroll_hours_csv")).status_code, 403)
        self.client.force_login(self.office)
        page = self.client.get(url)
        self.assertContains(page, "Al Laborer")
        self.assertContains(page, "Download CSV")
        csv = self.client.get(reverse("payroll_hours_csv") + f"?week={self.monday.isoformat()}")
        self.assertEqual(csv["Content-Type"], "text/csv; charset=utf-8")
        text = csv.content.decode()
        self.assertIn("Employee", text)
        self.assertIn("Al Laborer", text)
        self.assertIn("4.00", text)

    def test_bad_week_text_falls_back_to_this_week(self):
        self.assertEqual(payroll_hours.week_start(text="nonsense"), payroll_hours.week_start())
        self.assertEqual(payroll_hours.week_start(text="2026-10-14").weekday(), 0)


class DemoPayrollTests(HoursBase):
    def test_demo_hours_fill_the_report_once_and_include_every_kind(self):
        from ..demo import payroll as demo_payroll
        from ..models import Employee
        for e in (self.al, self.bo):
            Employee.objects.filter(pk=e.pk).update(active=True)
        n = demo_payroll.add_payroll()
        self.assertGreater(n, 20)
        self.assertEqual(demo_payroll.add_payroll(), 0)                  # safe to run twice
        kinds = set(TimeEntry.objects.values_list("activity", flat=True))
        self.assertEqual(kinds, {"job", "shop", "travel", "training"})
        self.assertFalse(TimeEntry.objects.filter(clock_out__isnull=True).exists())
        last = payroll_hours.build(payroll_hours.week_start(timezone.localdate() - timedelta(days=21)))
        self.assertTrue(last["rows"])
        self.assertTrue(any(r["overtime"] > 0 for r in last["rows"]))
        self.assertTrue(payroll_hours.build(payroll_hours.week_start(timezone.localdate() - timedelta(days=7)))["totals"]["unapproved"] > 0)

    def test_with_no_field_crew_a_fictional_crew_is_made(self):
        from ..demo import payroll as demo_payroll
        from ..models import Employee
        Employee.objects.filter(role__in=("crew_lead", "laborer")).update(active=False)
        n = demo_payroll.add_payroll()
        self.assertGreater(n, 20)
        self.assertEqual(Employee.objects.filter(hcp_id__startswith="demo-", active=True).count(), 5)
