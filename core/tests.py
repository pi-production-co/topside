from datetime import date, datetime, time, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import schedule as sched
from .models import (
    Contact,
    Crew,
    Employee,
    Job,
    Property,
    ScheduleEntry,
    StageDefinition,
    Subcontractor,
)

MONDAY = date(2026, 10, 5)  # a Monday


def at(day, hour, minute=0):
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))


class BoardTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        stage = StageDefinition.objects.create(key="lead", label="Lead")
        contact = Contact.objects.create(name="Pat Customer")
        site = Property.objects.create(contact=contact, address="12 Oak St", city="Little Rock")
        cls.job = Job.objects.create(site=site, primary_contact=contact, stage=stage)
        cls.lead = Employee.objects.create(name="Lee Lead", role="crew_lead")
        cls.a = Employee.objects.create(name="Al Laborer", role="laborer")
        cls.b = Employee.objects.create(name="Bo Laborer", role="laborer")
        cls.rep = Employee.objects.create(name="Sam Sales", role="sales")
        cls.owner = Employee.objects.create(name="Olive Owner", role="owner")
        cls.crew = Crew.objects.create(name="Crew A", lead=cls.lead)
        cls.crew.members.set([cls.a, cls.b])
        cls.sub = Subcontractor.objects.create(company="Roof Pros")

    def visit(self, day, start_h=7, end_h=15, days=0, **kwargs):
        kwargs.setdefault("kind", "install")
        return ScheduleEntry.objects.create(
            job=self.job,
            starts_at=at(day, start_h),
            ends_at=at(day + timedelta(days=days), end_h),
            **kwargs,
        )

    def lane(self, board, label):
        return next(lane for lane in board.lanes if lane.label == label)


class LaneTests(BoardTestBase):
    def test_snaps_to_monday_and_builds_day_headers(self):
        board = sched.build_board(date(2026, 10, 8), days=7)  # a Thursday
        self.assertEqual(board.start, MONDAY)
        self.assertEqual([d["col"] for d in board.days], [1, 2, 3, 4, 5, 6, 7])
        self.assertTrue(board.days[5]["is_weekend"] and board.days[6]["is_weekend"])

    def test_people_mode_crew_visit_shows_in_every_member_lane(self):
        self.visit(MONDAY, assigned_crew=self.crew)
        board = sched.build_board(MONDAY)
        for name in ("Lee Lead", "Al Laborer", "Bo Laborer"):
            self.assertEqual(len(self.lane(board, name).bars), 1, name)
        self.assertEqual(len(self.lane(board, "Sam Sales").bars), 0)  # empty lane still shown
        labels = [lane.label for lane in board.lanes]
        self.assertNotIn("Olive Owner", labels)  # owners are not field lanes

    def test_individual_overrides_replace_the_crew_roster(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        e.employees.set([self.a])
        board = sched.build_board(MONDAY)
        self.assertEqual(len(self.lane(board, "Al Laborer").bars), 1)
        self.assertEqual(len(self.lane(board, "Bo Laborer").bars), 0)

    def test_crews_mode_uses_one_lane_per_crew(self):
        self.visit(MONDAY, assigned_crew=self.crew)
        board = sched.build_board(MONDAY, mode=sched.CREWS)
        self.assertEqual(len(self.lane(board, "Crew A").bars), 1)
        self.assertNotIn("Al Laborer", [lane.label for lane in board.lanes])

    def test_crews_mode_shows_individuals_without_a_crew(self):
        e = self.visit(MONDAY, kind="inspection")
        e.employees.set([self.rep])
        board = sched.build_board(MONDAY, mode=sched.CREWS)
        self.assertEqual(len(self.lane(board, "Sam Sales").bars), 1)

    def test_subcontractor_lane(self):
        self.visit(MONDAY, assigned_subcontractor=self.sub)
        board = sched.build_board(MONDAY)
        self.assertEqual(len(self.lane(board, "Roof Pros").bars), 1)

    def test_unassigned_visits_split_deliveries_from_needs_assignment(self):
        self.visit(MONDAY, kind="delivery")
        self.visit(MONDAY, kind="tearoff")
        board = sched.build_board(MONDAY)
        self.assertEqual(len(self.lane(board, "Material deliveries").bars), 1)
        self.assertEqual(len(self.lane(board, "Needs assignment").bars), 1)
        self.assertEqual(board.lanes[0].label, "Needs assignment")  # attention lane sorts first

    def test_crew_with_no_roster_falls_back_to_a_crew_lane(self):
        empty = Crew.objects.create(name="Crew B")
        self.visit(MONDAY, assigned_crew=empty)
        board = sched.build_board(MONDAY)
        self.assertEqual(len(self.lane(board, "Crew B").bars), 1)

    def test_cancelled_hidden_and_out_of_range_ignored(self):
        self.visit(MONDAY, assigned_crew=self.crew, status="cancelled")
        self.visit(MONDAY + timedelta(days=14), assigned_crew=self.crew)
        self.assertEqual(sched.build_board(MONDAY).entry_count, 0)


class PlacementTests(BoardTestBase):
    def test_multi_day_visit_spans_columns(self):
        self.visit(MONDAY, days=2, assigned_crew=self.crew)  # Mon 7am -> Wed 3pm
        bar = self.lane(sched.build_board(MONDAY), "Al Laborer").bars[0]
        self.assertEqual((bar.col, bar.span), (1, 3))
        self.assertFalse(bar.starts_before or bar.ends_after)

    def test_visit_ending_at_midnight_does_not_claim_the_next_day(self):
        ScheduleEntry.objects.create(job=self.job, kind="install", assigned_crew=self.crew, starts_at=at(MONDAY, 7), ends_at=at(MONDAY + timedelta(days=1), 0))
        bar = self.lane(sched.build_board(MONDAY), "Al Laborer").bars[0]
        self.assertEqual((bar.col, bar.span), (1, 1))

    def test_visit_crossing_the_range_is_clamped_and_marked(self):
        self.visit(MONDAY - timedelta(days=2), days=4, assigned_crew=self.crew)  # Sat -> Wed
        bar = self.lane(sched.build_board(MONDAY), "Al Laborer").bars[0]
        self.assertEqual((bar.col, bar.span), (1, 3))
        self.assertTrue(bar.starts_before)
        self.visit(MONDAY + timedelta(days=5), days=4, assigned_crew=self.crew)  # Sat -> Wed next week
        bars = self.lane(sched.build_board(MONDAY), "Al Laborer").bars
        self.assertTrue(any(b.ends_after for b in bars))

    def test_overlapping_bars_stack_into_rows(self):
        self.visit(MONDAY, days=1, assigned_crew=self.crew)
        self.visit(MONDAY + timedelta(days=1), start_h=16, end_h=18, kind="cleanup", assigned_crew=self.crew)
        lane = self.lane(sched.build_board(MONDAY), "Al Laborer")
        self.assertEqual(lane.rows, 2)
        self.assertEqual(sorted(b.row for b in lane.bars), [0, 1])

    def test_back_to_back_days_share_a_row(self):
        self.visit(MONDAY, assigned_crew=self.crew)
        self.visit(MONDAY + timedelta(days=1), assigned_crew=self.crew)
        self.assertEqual(self.lane(sched.build_board(MONDAY), "Al Laborer").rows, 1)

    def test_time_label_has_no_platform_specific_formats(self):
        self.visit(MONDAY, start_h=7, end_h=15, assigned_crew=self.crew)
        bar = self.lane(sched.build_board(MONDAY), "Al Laborer").bars[0]
        self.assertEqual(bar.time_label, "7am-3pm")
        self.assertIn("Install", bar.tooltip)


class ConflictTests(BoardTestBase):
    def test_overlapping_times_in_one_lane_are_flagged(self):
        self.visit(MONDAY, start_h=7, end_h=15, assigned_crew=self.crew)
        self.visit(MONDAY, start_h=13, end_h=16, kind="cleanup", assigned_crew=self.crew)
        board = sched.build_board(MONDAY, mode=sched.CREWS)
        lane = self.lane(board, "Crew A")
        self.assertTrue(all(b.conflict for b in lane.bars))
        self.assertEqual(board.conflict_pairs, 1)

    def test_same_day_but_different_hours_is_not_a_conflict(self):
        self.visit(MONDAY, start_h=7, end_h=10, assigned_crew=self.crew)
        self.visit(MONDAY, start_h=13, end_h=16, kind="cleanup", assigned_crew=self.crew)
        self.assertEqual(sched.build_board(MONDAY, mode=sched.CREWS).conflict_pairs, 0)

    def test_rained_out_visits_never_conflict(self):
        self.visit(MONDAY, assigned_crew=self.crew, status="rained_out")
        self.visit(MONDAY, assigned_crew=self.crew)
        self.assertEqual(sched.build_board(MONDAY).conflict_pairs, 0)

    def test_person_double_booked_across_two_crews(self):
        other = Crew.objects.create(name="Crew B", lead=self.lead)
        other.members.set([self.a])
        self.visit(MONDAY, assigned_crew=self.crew)
        self.visit(MONDAY, assigned_crew=other)
        board = sched.build_board(MONDAY)  # people mode: Al is in both
        self.assertTrue(all(b.conflict for b in self.lane(board, "Al Laborer").bars))
        self.assertFalse(any(b.conflict for b in self.lane(board, "Bo Laborer").bars))

    def test_unassigned_lanes_do_not_report_conflicts(self):
        self.visit(MONDAY, kind="tearoff")
        self.visit(MONDAY, kind="install")
        self.assertEqual(sched.build_board(MONDAY).conflict_pairs, 0)


class ViewTests(BoardTestBase):
    def setUp(self):
        user = get_user_model().objects.create_superuser("boss", "boss@example.com", "pw")
        self.client.force_login(user)

    def test_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse("schedule_board"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])

    def test_renders_all_modes_and_ranges(self):
        self.visit(MONDAY, assigned_crew=self.crew)
        for qs in ("", "?start=2026-10-05&days=14", "?mode=crews", "?start=garbage&days=99&mode=nope"):
            response = self.client.get(reverse("schedule_board") + qs)
            self.assertEqual(response.status_code, 200, qs)
        response = self.client.get(reverse("schedule_board") + "?start=2026-10-05")
        self.assertContains(response, "Install")
        self.assertContains(response, "12 Oak St")

    def test_add_form_prefills_dates_and_lane_assignment(self):
        url = reverse("admin:core_scheduleentry_add") + f"?day=2026-10-06&assigned_crew={self.crew.pk}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        form = response.context["adminform"].form
        self.assertEqual(timezone.localtime(form.initial["starts_at"]).strftime("%Y-%m-%d %H:%M"), "2026-10-06 07:00")
        self.assertEqual(timezone.localtime(form.initial["ends_at"]).strftime("%H:%M"), "15:00")
        self.assertEqual(str(form.initial["assigned_crew"]), str(self.crew.pk))

    def test_add_form_survives_a_bad_day_value(self):
        response = self.client.get(reverse("admin:core_scheduleentry_add") + "?day=nonsense")
        self.assertEqual(response.status_code, 200)

    def test_saving_from_the_board_returns_to_the_board(self):
        entry = self.visit(MONDAY, assigned_crew=self.crew)
        url = reverse("admin:core_scheduleentry_change", args=[entry.pk]) + "?from_board=1&board_start=2026-10-05&board_days=7&board_mode=crews"
        data = {
            "job": self.job.pk,
            "kind": "install",
            "starts_at_0": "2026-10-05",
            "starts_at_1": "07:00:00",
            "ends_at_0": "2026-10-05",
            "ends_at_1": "15:00:00",
            "assigned_crew": self.crew.pk,
            "status": "confirmed",
            "notes": "",
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["adminform"].form.errors)
        self.assertTrue(response["Location"].startswith(reverse("schedule_board")))
        self.assertIn("mode=crews", response["Location"])
