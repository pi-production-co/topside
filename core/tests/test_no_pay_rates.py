"""Tests: pay rates are no longer kept or used (r332). Pay is in QuickBooks; Topside keeps hours."""
# ruff: noqa
from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from ..models import Employee, EmployeePayRate, TimeEntry
from .common import DashboardBase


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        self.emp = Employee.objects.create(name="Lou Laborer", role="laborer")
        EmployeePayRate.objects.create(employee=self.emp, hourly_rate_cents=5000, effective_from=timezone.localdate() - timedelta(days=400))      # an old saved rate: kept, but never used
        self.job1 = self.job("scheduled", contract_total_cents=1000000)

    def entry(self, hours=4, rate=0, job=None):
        start = timezone.now() - timedelta(days=2)
        e = TimeEntry.objects.create(employee=self.emp, job=job or self.job1, clock_in=start, clock_out=start + timedelta(hours=hours), hourly_rate_cents=rate)
        TimeEntry.objects.filter(pk=e.pk).update(approved_at=timezone.now())
        return e


class NothingIsPriced(Base):
    def test_a_new_time_entry_saves_no_rate_even_when_an_old_pay_rate_exists(self):
        self.assertEqual(self.entry().hourly_rate_cents, 0)

    def test_wages_are_not_part_of_the_job_cost_even_if_an_old_rate_sits_on_the_entry(self):
        self.entry(hours=8, rate=5000)
        cs = self.job1.cost_summary()
        self.assertEqual((cs["in_house_labor_cents"], cs["total_cost_cents"]), (0, 0))
        self.assertEqual(cs["in_house_hours"], Decimal(8))

    def test_the_jobs_cost_box_shows_hours_not_dollars(self):
        from django.contrib import admin
        from .. import admin as core_admin
        self.entry(hours=3)
        text = str(core_admin.JobAdmin(type(self.job1), admin.site).cost_summary_display(self.job1))
        self.assertIn("3.0 hours (pay is in QuickBooks)", text)


class NoRateOnAnyScreen(Base):
    def test_the_employee_pages_have_no_pay_rate(self):
        page = self.client.get(reverse("admin:core_employee_change", args=[self.emp.pk])).content.decode().lower()
        self.assertNotIn("pay rate", page)
        self.assertNotIn("hourly rate", page)
        self.assertNotIn("pay_rates", page)
        lst = self.client.get(reverse("admin:core_employee_changelist")).content.decode()
        self.assertNotIn("Current $/hr", lst)

    def test_time_entry_pages_have_no_rate(self):
        e = self.entry()
        page = self.client.get(reverse("admin:core_timeentry_change", args=[e.pk])).content.decode()
        self.assertNotIn("hourly_rate_cents", page)
        self.assertNotIn("hourly rate", page.lower())
        lst = self.client.get(reverse("admin:core_timeentry_changelist")).content.decode()
        self.assertNotIn(">Rate<", lst)

    def test_the_job_page_time_list_has_no_rate(self):
        self.entry()
        page = self.client.get(reverse("admin:core_job_change", args=[self.job1.pk])).content.decode()
        self.assertNotIn("hourly_rate_cents", page)


class ReportsShowHours(Base):
    def test_the_profit_report_shows_labor_hours(self):
        today = timezone.localdate()
        done = self.job("paid", name="Done Co", address="9 Oak St", contract_total_cents=500000, sold_at=today, completed_at=today)
        self.entry(hours=6, job=done)
        r = self.client.get(reverse("profit_report"), {"period": "all"})
        self.assertContains(r, "Labor hrs")
        self.assertContains(r, ">6.0<")
        self.assertContains(r, "labor hours")
        self.assertNotContains(r, "saved pay rate")

    def test_the_money_summary_and_its_csv_use_hours(self):
        self.entry(hours=6)
        r = self.client.get(reverse("money_summary"), {"period": "ytd"})
        self.assertContains(r, "Labor hrs")
        csv_text = self.client.get(reverse("money_summary"), {"period": "ytd", "format": "csv"}).content.decode()
        self.assertIn("In-house labor (hours)", csv_text)
        self.assertNotIn("In-house labor,", csv_text)
