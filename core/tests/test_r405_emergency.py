"""Tests (r405): Emergency tarp, as a Job type and a visit type. Always $500; its visit goes on top of the crew's day: never a clash,
shown first on the schedule and on My day."""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from core import job_class, job_names, myday, schedule as sched, visit_availability as va
from core.models import Job, ScheduleEntry

from .test_r396_job_form import form_data
from .test_r398_visit_form import VisitBase, at

J, W, C = Job.JobType, Job.WorkType, Job.CustomerType


class EmergencyJob(VisitBase):
    def add_job(self, **extra):
        url = reverse("admin:core_job_add")
        data = form_data(self.client.get(url))
        data.update(primary_contact=self.contact.pk, site=self.job.site.pk, work_type="emergency", customer_type="residential", **extra)
        before = set(Job.objects.values_list("pk", flat=True))
        r = self.client.post(url, data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["adminform"].form.errors)
        return Job.objects.exclude(pk__in=before).get()

    def test_a_job_type_on_the_form_with_its_own_name(self):
        self.assertContains(self.client.get(reverse("admin:core_job_add")), 'value="emergency"')
        self.assertEqual(job_names.follow_type("Re-roof 2026.12.07", "emergency"), "Emergency tarp 2026.12.07")
        self.assertEqual(job_class.job_type_for(W.EMERGENCY, C.RESIDENTIAL, False), J.REPAIR)      # follows the repair stages
        self.assertEqual(job_class.job_type_for(W.EMERGENCY, C.RESIDENTIAL, True), J.INSURANCE)

    def test_a_new_emergency_job_is_500_with_nothing_to_order(self):
        job = self.add_job()
        self.assertEqual(job.contract_total_cents, 50_000)
        self.assertFalse(job.needs_materials)
        self.assertEqual(job.name, f"Emergency tarp {timezone.localdate():%Y.%m.%d}")

    def test_a_total_someone_typed_is_kept(self):
        self.assertEqual(job_class.emergency_price(W.EMERGENCY, 75_000), 75_000)
        self.assertEqual(job_class.emergency_price(W.REPAIR, 0), 0)

    def test_job_page_books_an_emergency_visit(self):
        Job.objects.filter(pk=self.job.pk).update(work_type="emergency")
        self.assertContains(self.client.get(reverse("job_overview", args=[self.job.pk])), "kind=emergency")


class EmergencyVisit(VisitBase):
    def setUp(self):
        super().setUp()
        self.install = ScheduleEntry.objects.create(job=self.job, kind="install", starts_at=at(self.day, 7), ends_at=at(self.day, 15), assigned_crew=self.crew)

    def tarp(self, start=10, end=12):
        return ScheduleEntry.objects.create(job=self.job, kind="emergency", starts_at=at(self.day, start), ends_at=at(self.day, end), assigned_crew=self.crew)

    def test_never_a_clash_either_way(self):
        t = self.tarp()
        self.assertEqual(va.clashes(t), [])
        self.assertEqual(va.clashes(self.install), [])
        self.assertEqual([e.pk for e in va.bumped(t)], [self.install.pk])

    def test_first_on_the_board_and_no_conflict_flag(self):
        t = self.tarp()
        board = sched.build_board(sched.snap_to_monday(self.day), days=7, mode=sched.CREWS)
        lane = next(lane for lane in board.lanes if lane.kind == "crew" and lane.bars)
        day_bars = [b for b in lane.bars if b.first == self.day]
        self.assertEqual(day_bars[0].entry.pk, t.pk)
        self.assertFalse(any(b.conflict for b in lane.bars))

    def test_first_on_my_day(self):
        t = self.tarp(13, 15)
        lo = at(self.day, 0)
        visits = [e.pk for e, _ in myday.visits_for(self.lee, lo, lo + timedelta(days=1))]
        self.assertEqual(visits[0], t.pk)

    def test_booking_form_starts_today_and_says_what_it_lands_on(self):
        r = self.client.get(self.url + f"?kind=emergency&job={self.job.pk}")
        form = r.context["adminform"].form
        self.assertEqual(form.initial["kind"], "emergency")
        start = timezone.localtime(form.initial["starts_at"])
        self.assertEqual(start.date(), timezone.localtime(timezone.now() + timedelta(minutes=30)).date())
        self.assertEqual(form.initial["ends_at"] - form.initial["starts_at"], timedelta(hours=2))
        r = self.post(kind="emergency", assigned_crew=self.crew.pk, starts_at_1="10:00", ends_at_1="12:00")
        self.assertContains(r, "Emergency tarp added first on the day, ahead of:")
        self.assertNotContains(r, "overlaps")

    def test_schedule_views_offer_it(self):
        self.assertContains(self.client.get(reverse("schedule_board")), 'id="sb-add-emergency"')
        self.assertContains(self.client.get(reverse("schedule_day")), "kind=emergency")
