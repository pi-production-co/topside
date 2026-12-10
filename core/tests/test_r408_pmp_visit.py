"""Tests (r408): PMP, a visit type of its own (preventive maintenance), beside Install, Punch list and the rest."""
from django.urls import reverse

from core import job_people, schedule as sched
from core.models import Job, ScheduleEntry

from .test_r398_visit_form import VisitBase, at


class PmpVisit(VisitBase):
    def test_on_the_booking_form(self):
        r = self.client.get(self.url + f"?kind=pmp&job={self.job.pk}")
        self.assertContains(r, 'value="pmp"')
        self.assertEqual(r.context["adminform"].form.initial["kind"], "pmp")

    def test_saves_and_shows_on_the_board_in_its_own_color(self):
        e = ScheduleEntry.objects.create(job=self.job, kind="pmp", starts_at=at(self.day, 8), ends_at=at(self.day, 11), assigned_crew=self.crew)
        self.assertEqual(e.get_kind_display(), "PMP")
        r = self.client.get(reverse("schedule_board") + f"?start={sched.snap_to_monday(self.day):%Y-%m-%d}")
        self.assertContains(r, "--k-pmp:")
        self.assertContains(r, "k-pmp")

    def test_roof_work_a_rain_day_affects_and_needs_someone(self):
        self.assertIn(ScheduleEntry.Kind.PMP, sched.WEATHER_KINDS)
        self.assertIn(ScheduleEntry.Kind.PMP, job_people.WORK_KINDS)

    def test_a_pmp_job_books_a_pmp_visit(self):
        Job.objects.filter(pk=self.job.pk).update(work_type="pmp")
        self.assertContains(self.client.get(reverse("job_overview", args=[self.job.pk])), "kind=pmp")
        Job.objects.filter(pk=self.job.pk).update(work_type="repair")
        self.assertNotContains(self.client.get(reverse("job_overview", args=[self.job.pk])), "kind=pmp")
