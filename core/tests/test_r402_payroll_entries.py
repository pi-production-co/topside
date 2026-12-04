"""Tests (r402): Payroll hours shows each person's time entries under their row, sorted by job, with a Job + travel total and approving."""
from decimal import Decimal

from django.urls import reverse

from core import payroll_hours
from core.models import Job, TimeEntry

from .test_payroll_hours import HoursBase, at


class Entries(HoursBase):
    def setUp(self):
        super().setUp()
        Job.objects.filter(pk=self.job1.pk).update(name="Zeller roof")
        self.job1.refresh_from_db()
        self.other = Job.objects.create(name="Adams repair", primary_contact=self.job1.primary_contact, site=self.job1.site, stage=self.job1.stage)
        d = self.monday
        self.z = self.entry(self.al, d, 7, 11)                                       # 4 on Zeller
        self.t = self.entry(self.al, d, 11, 12, job=False, activity="travel")       # 1 travel
        self.a = TimeEntry.objects.create(employee=self.al, job=self.other, clock_in=at(d, 12), clock_out=at(d, 15), approved_at=at(d, 16))   # 3 on Adams
        self.s = self.entry(self.al, d, 15, 17, job=False, activity="shop")         # 2 shop
        self.url = reverse("payroll_hours") + f"?week={self.monday.isoformat()}"

    def test_job_plus_travel_and_entries_sorted_by_job(self):
        row = payroll_hours.build(self.monday)["rows"][0]
        self.assertEqual(row["job_travel"], Decimal(8))
        self.assertEqual(row["total"], Decimal(10))
        self.assertEqual([e["id"] for e in row["entries"]], [self.a.pk, self.z.pk, self.s.pk, self.t.pk])     # Adams, Zeller, then Shop, Travel
        self.assertEqual(payroll_hours.build(self.monday)["totals"]["job_travel"], Decimal(8))

    def test_page_shows_entries_under_the_person(self):
        self.client.force_login(self.office)
        r = self.client.get(self.url)
        self.assertContains(r, "Job + travel")
        self.assertContains(r, f'id="k{self.al.pk}"')
        self.assertContains(r, "Adams repair")
        self.assertContains(r, "Approve all")
        self.assertContains(r, reverse("admin:core_timeentry_change", args=[self.z.pk]))

    def test_csv_keeps_its_columns_and_adds_job_plus_travel_at_the_end(self):
        text = payroll_hours.to_csv(payroll_hours.build(self.monday)).splitlines()
        self.assertTrue(text[0].endswith("Still clocked in,Job + travel"))
        self.assertTrue(text[1].endswith(",8.00"))

    def test_approve_from_the_page(self):
        self.client.force_login(self.office)
        ids = payroll_hours.build(self.monday)["rows"][0]["unapproved_ids"]
        r = self.client.post(reverse("payroll_hours_approve"), {"ids": ids, "week": self.monday.isoformat(), "person": self.al.pk})
        self.assertRedirects(r, self.url + f"&person={self.al.pk}#p{self.al.pk}", fetch_redirect_response=False)
        self.assertFalse(TimeEntry.objects.filter(approved_at__isnull=True).exists())

    def test_approving_needs_change_permission(self):
        self.client.force_login(self.al_user)
        r = self.client.post(reverse("payroll_hours_approve"), {"ids": str(self.z.pk)})
        self.assertEqual(r.status_code, 403)
        self.assertIsNone(TimeEntry.objects.get(pk=self.z.pk).approved_at)

    def test_open_entries_are_never_approved(self):
        open_one = TimeEntry.objects.create(employee=self.bo, job=self.job1, clock_in=at(self.monday, 8))
        self.assertEqual(payroll_hours.approve([open_one.pk]), 0)
