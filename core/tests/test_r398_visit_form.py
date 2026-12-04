"""Tests (r398): the Add schedule entry form. No work items or status on a new visit (it is Confirmed when saved); estimates and
inspections pick estimators, other visits a crew or sub; the availability calendar and the overlap warning."""
from datetime import datetime, time, timedelta

from django.urls import reverse
from django.utils import timezone

from core import visit_availability as va
from core.models import Crew, Employee, ScheduleEntry

from .common import EstimateBase


def at(day, hour, minute=0):
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))


class VisitBase(EstimateBase):
    def setUp(self):
        super().setUp()
        self.sam = Employee.objects.create(name="Sam Estimator", role=Employee.Role.SALES)
        self.lee = Employee.objects.create(name="Lee Laborer", role=Employee.Role.LABORER)
        self.crew = Crew.objects.create(name="Crew A")
        self.crew.members.add(self.lee)
        self.day = timezone.localdate() + timedelta(days=7)
        self.url = reverse("admin:core_scheduleentry_add")

    def post(self, **extra):
        data = {"job": self.job.pk, "kind": "estimate", "starts_at_0": self.day.isoformat(), "starts_at_1": "09:00",
                "ends_at_0": self.day.isoformat(), "ends_at_1": "10:00", "notes": ""}
        data.update(extra)
        return self.client.post(self.url, data, follow=True)


class NewVisitForm(VisitBase):
    def test_new_visit_asks_only_what_a_scheduler_needs(self):
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        for gone in ('name="status"', 'name="work_items-TOTAL_FORMS"', 'name="hcp_ref"', "Hold down"):
            self.assertNotContains(r, gone)
        for there in ('name="estimators"', 'name="assigned_crew"', 'id="va"', "core/visit_form.js", 'type="checkbox" name="employees"'):
            self.assertContains(r, there)
        self.assertContains(r, "Sam Estimator")

    def test_estimators_list_has_only_estimators(self):
        names = set(va.estimators().values_list("name", flat=True))
        self.assertIn("Sam Estimator", names)
        self.assertNotIn("Lee Laborer", names)

    def test_saving_makes_it_confirmed_with_the_estimator(self):
        self.post(estimators=[self.sam.pk], assigned_crew=self.crew.pk)            # a crew left over from switching type is dropped
        v = ScheduleEntry.objects.get(job=self.job, kind="estimate")
        self.assertEqual(v.status, ScheduleEntry.Status.CONFIRMED)
        self.assertEqual(list(v.employees.all()), [self.sam])
        self.assertIsNone(v.assigned_crew)

    def test_a_work_visit_keeps_its_crew_and_people(self):
        self.post(kind="install", assigned_crew=self.crew.pk, employees=[self.sam.pk], estimators=[self.lee.pk])
        v = ScheduleEntry.objects.get(job=self.job, kind="install")
        self.assertEqual(v.assigned_crew, self.crew)
        self.assertEqual(list(v.employees.all()), [self.sam])

    def test_board_plus_link_still_fills_in_the_person(self):
        r = self.client.get(self.url + f"?kind=estimate&day={self.day.isoformat()}&employees={self.sam.pk}")
        self.assertEqual(r.context["adminform"].form.initial["estimators"], [self.sam.pk])

    def test_overlap_warning_after_save(self):
        other = ScheduleEntry.objects.create(job=self.job, kind="estimate", starts_at=at(self.day, 9, 30), ends_at=at(self.day, 10, 30))
        other.employees.add(self.sam)
        r = self.post(estimators=[self.sam.pk])
        self.assertContains(r, "Saved, but this overlaps")

    def test_existing_visit_still_has_status_and_work_items(self):
        v = ScheduleEntry.objects.create(job=self.job, kind="install", starts_at=at(self.day, 7), ends_at=at(self.day, 15), assigned_crew=self.crew)
        r = self.client.get(reverse("admin:core_scheduleentry_change", args=[v.pk]))
        self.assertContains(r, 'name="status"')
        self.assertContains(r, 'name="work_items-TOTAL_FORMS"')


class Availability(VisitBase):
    def test_week_shows_bookings_for_estimators_and_crews(self):
        e = ScheduleEntry.objects.create(job=self.job, kind="estimate", starts_at=at(self.day, 9), ends_at=at(self.day, 10))
        e.employees.add(self.sam)
        ScheduleEntry.objects.create(job=self.job, kind="install", starts_at=at(self.day, 7), ends_at=at(self.day, 15), assigned_crew=self.crew)
        ScheduleEntry.objects.create(job=self.job, kind="install", starts_at=at(self.day, 7), ends_at=at(self.day, 15), assigned_crew=self.crew, status="cancelled")
        r = self.client.get(reverse("schedule_availability"), {"day": self.day.isoformat(), "kind": "estimate", "picked": f"emp:{self.sam.pk}"})
        data = r.json()
        self.assertEqual(len(data["days"]), 7)
        sam = next(lane for lane in data["lanes"] if lane["key"] == f"emp:{self.sam.pk}")
        self.assertTrue(sam["picked"])
        self.assertEqual(len(sam["days"][self.day.isoformat()]), 1)
        work = self.client.get(reverse("schedule_availability"), {"day": self.day.isoformat(), "kind": "install"}).json()
        crew = next(lane for lane in work["lanes"] if lane["key"] == f"crew:{self.crew.pk}")
        self.assertEqual(len(crew["days"][self.day.isoformat()]), 1)                 # the cancelled one does not count

    def test_needs_schedule_permission(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_user("nobody", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("schedule_availability")).status_code, 403)
