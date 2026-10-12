from datetime import date, datetime, time, timedelta

from django.contrib.auth import get_user_model
import unittest

from django.db import connection as _conn
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import directory as dir_
from . import visit_list as vl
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
            "work_items-TOTAL_FORMS": "0", "work_items-INITIAL_FORMS": "0", "work_items-MIN_NUM_FORMS": "0", "work_items-MAX_NUM_FORMS": "1000",
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["adminform"].form.errors)
        self.assertTrue(response["Location"].startswith(reverse("schedule_board")))
        self.assertIn("mode=crews", response["Location"])


# ---------------------------------------------------------------------------
# Drag to reschedule
# ---------------------------------------------------------------------------
import json  # noqa: E402

from django.contrib.auth.models import Permission  # noqa: E402

from . import moves  # noqa: E402
from .models import TimeEntry  # noqa: E402


class MoveRuleTests(BoardTestBase):
    def move(self, entry, **kwargs):
        return moves.apply_move(ScheduleEntry.objects.get(pk=entry.pk), **kwargs)

    def local(self, dt):
        return timezone.localtime(dt)

    def test_shifting_days_keeps_times_and_length(self):
        e = self.visit(MONDAY, start_h=7, end_h=15, days=2, assigned_crew=self.crew)  # Mon 7am -> Wed 3pm
        r = self.move(e, delta_days=3)
        s, en = self.local(r["entry"].starts_at), self.local(r["entry"].ends_at)
        self.assertEqual((s.date(), s.hour, en.date(), en.hour), (MONDAY + timedelta(days=3), 7, MONDAY + timedelta(days=5), 15))
        self.assertFalse(r["created"])
        self.assertEqual(r["entry"].pk, e.pk)

    def test_wall_clock_time_survives_a_daylight_saving_change(self):
        friday = date(2026, 10, 30)  # US clocks fall back Sunday Nov 1, 2026
        e = self.visit(friday, start_h=7, end_h=15, assigned_crew=self.crew)
        r = self.move(e, delta_days=3)  # Monday Nov 2
        s = self.local(r["entry"].starts_at)
        self.assertEqual((s.date(), s.hour, s.minute), (date(2026, 11, 2), 7, 0))

    def test_moving_earlier_works_too(self):
        e = self.visit(MONDAY + timedelta(days=2), assigned_crew=self.crew)
        r = self.move(e, delta_days=-2)
        self.assertEqual(self.local(r["entry"].starts_at).date(), MONDAY)

    def test_dropping_where_it_already_is_is_rejected(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        with self.assertRaisesMessage(moves.MoveError, "Nothing to change"):
            self.move(e, delta_days=0, lane_key=f"crew:{self.crew.pk}", from_lane_key=f"crew:{self.crew.pk}")

    def test_absurd_shifts_rejected(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        with self.assertRaises(moves.MoveError):
            self.move(e, delta_days=100000)

    # -- assignment ---------------------------------------------------------
    def test_needs_assignment_to_crew_in_crews_view(self):
        e = self.visit(MONDAY, kind="tearoff")
        r = self.move(e, lane_key=f"crew:{self.crew.pk}", from_lane_key="attention", mode=sched.CREWS)
        self.assertEqual(r["entry"].assigned_crew, self.crew)
        self.assertIn("Crew A", r["summary"])

    def test_dragging_to_needs_assignment_unassigns_everything(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        e.employees.set([self.a])
        r = self.move(e, lane_key="attention", from_lane_key=f"crew:{self.crew.pk}", mode=sched.CREWS)
        self.assertIsNone(r["entry"].assigned_crew)
        self.assertEqual(list(r["entry"].employees.all()), [])
        self.assertIn("unassigned", r["summary"])

    def test_crew_to_sub_clears_the_crew(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        r = self.move(e, lane_key=f"sub:{self.sub.pk}", from_lane_key=f"crew:{self.crew.pk}", mode=sched.CREWS)
        self.assertIsNone(r["entry"].assigned_crew)
        self.assertEqual(r["entry"].assigned_subcontractor, self.sub)
        r["entry"].full_clean()  # still valid: never both a crew and a sub

    def test_deliveries_lane_only_accepts_deliveries(self):
        e = self.visit(MONDAY, kind="tearoff")
        with self.assertRaisesMessage(moves.MoveError, "Only material deliveries"):
            self.move(e, lane_key="deliveries", from_lane_key="attention")
        d = self.visit(MONDAY, kind="delivery", assigned_crew=self.crew)
        r = self.move(d, lane_key="deliveries", from_lane_key=f"crew:{self.crew.pk}", mode=sched.CREWS)
        self.assertIsNone(r["entry"].assigned_crew)

    def test_unassigned_visit_onto_a_person_assigns_just_that_person(self):
        e = self.visit(MONDAY, kind="inspection")
        r = self.move(e, lane_key=f"emp:{self.rep.pk}", from_lane_key="attention")
        self.assertEqual(list(r["entry"].employees.all()), [self.rep])
        self.assertIsNone(r["entry"].assigned_crew)

    def test_swapping_one_individually_assigned_person_for_another(self):
        e = self.visit(MONDAY, kind="inspection")
        e.employees.set([self.rep])
        other = Employee.objects.create(name="Priya", role="sales")
        r = self.move(e, lane_key=f"emp:{other.pk}", from_lane_key=f"emp:{self.rep.pk}")
        self.assertEqual(list(r["entry"].employees.all()), [other])

    def test_crew_visit_cannot_be_moved_one_person_at_a_time(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        with self.assertRaisesMessage(moves.MoveError, "Crews view"):
            self.move(e, lane_key=f"emp:{self.rep.pk}", from_lane_key=f"emp:{self.a.pk}", mode=sched.PEOPLE)
        # ...and nothing was changed by the failed attempt
        e.refresh_from_db()
        self.assertEqual(e.assigned_crew, self.crew)

    def test_horizontal_move_in_people_view_is_always_fine_for_crew_visits(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        r = self.move(e, delta_days=1, lane_key=f"emp:{self.a.pk}", from_lane_key=f"emp:{self.a.pk}", mode=sched.PEOPLE)
        self.assertEqual(r["entry"].assigned_crew, self.crew)

    def test_unknown_or_deleted_lanes_are_rejected(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        for bad in ("bogus:1", "crew:99999", "emp:99999", "sub:99999"):
            with self.assertRaises(moves.MoveError, msg=bad):
                self.move(e, lane_key=bad, from_lane_key=f"crew:{self.crew.pk}", mode=sched.CREWS)

    # -- rain ----------------------------------------------------------------
    def test_dragging_a_rained_out_visit_creates_a_linked_copy(self):
        e = self.visit(MONDAY, assigned_crew=self.crew, status="rained_out", notes="tarp the back")
        r = self.move(e, delta_days=2)
        e.refresh_from_db()
        self.assertEqual(e.status, "rained_out")  # history untouched
        self.assertEqual(self.local(e.starts_at).date(), MONDAY)
        new = r["entry"]
        self.assertTrue(r["created"] and new.pk != e.pk)
        self.assertEqual((new.status, new.rescheduled_from, new.notes, new.assigned_crew), ("planned", e, "tarp the back", self.crew))
        self.assertEqual(self.local(new.starts_at).date(), MONDAY + timedelta(days=2))
        self.assertIn("Rescheduled", r["summary"])

    def test_a_rained_out_visit_cannot_be_rescheduled_twice(self):
        e = self.visit(MONDAY, assigned_crew=self.crew, status="rained_out")
        self.move(e, delta_days=1)
        with self.assertRaisesMessage(moves.MoveError, "already rescheduled"):
            self.move(e, delta_days=2)

    def test_rained_out_visit_needs_a_real_change(self):
        e = self.visit(MONDAY, assigned_crew=self.crew, status="rained_out")
        with self.assertRaises(moves.MoveError):
            self.move(e, delta_days=0)
        self.assertEqual(ScheduleEntry.objects.count(), 1)

    # -- cautions ------------------------------------------------------------
    def test_double_booking_is_reported_not_blocked(self):
        self.visit(MONDAY + timedelta(days=1), assigned_crew=self.crew)
        e = self.visit(MONDAY, assigned_crew=self.crew)
        r = self.move(e, delta_days=1)  # lands on top of the other visit
        self.assertEqual(self.local(r["entry"].starts_at).date(), MONDAY + timedelta(days=1))  # it moved
        self.assertTrue(any("Double-booked" in w for w in r["warnings"]))

    def test_no_warning_when_nothing_collides(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        self.assertEqual(self.move(e, delta_days=1)["warnings"], [])

    def test_shared_person_across_crews_is_caught(self):
        other = Crew.objects.create(name="Crew B", lead=self.lead)
        other.members.set([self.a])
        self.visit(MONDAY + timedelta(days=1), assigned_crew=other)
        e = self.visit(MONDAY, assigned_crew=self.crew)
        r = self.move(e, delta_days=1)
        self.assertTrue(any("Al Laborer" in w for w in r["warnings"]), r["warnings"])

    def test_expired_sub_insurance_is_flagged(self):
        self.sub.coi_expires_on = MONDAY + timedelta(days=1)
        self.sub.save()
        e = self.visit(MONDAY, assigned_subcontractor=self.sub)
        self.assertEqual(self.move(e, delta_days=1)["warnings"], [])  # expires that day: still fine
        r = self.move(ScheduleEntry.objects.get(pk=e.pk), delta_days=2)
        self.assertTrue(any("insurance certificate" in w for w in r["warnings"]), r["warnings"])

    # -- undo ----------------------------------------------------------------
    def test_undo_restores_day_and_assignment(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        r = self.move(e, delta_days=3, lane_key=f"sub:{self.sub.pk}", from_lane_key=f"crew:{self.crew.pk}", mode=sched.CREWS)
        moves.restore(r["undo"])
        e.refresh_from_db()
        self.assertEqual(self.local(e.starts_at).date(), MONDAY)
        self.assertEqual((e.assigned_crew, e.assigned_subcontractor), (self.crew, None))

    def test_undo_restores_individual_people(self):
        e = self.visit(MONDAY, kind="inspection")
        e.employees.set([self.rep, self.a])
        r = self.move(e, lane_key="attention", from_lane_key=f"emp:{self.rep.pk}")
        self.assertEqual(list(e.employees.all()), [])
        moves.restore(r["undo"])
        self.assertEqual(sorted(e.employees.values_list("pk", flat=True)), sorted([self.rep.pk, self.a.pk]))

    def test_undoing_a_rain_reschedule_removes_the_copy(self):
        e = self.visit(MONDAY, assigned_crew=self.crew, status="rained_out")
        r = self.move(e, delta_days=1)
        self.assertEqual(ScheduleEntry.objects.count(), 2)
        moves.restore(r["undo"])
        self.assertEqual(ScheduleEntry.objects.count(), 1)
        e.refresh_from_db()
        self.assertEqual(e.status, "rained_out")

    def test_undo_with_a_garbage_payload_fails_cleanly(self):
        for payload in ({}, {"id": 99999}, {"id": 1, "starts_at": "nope"}, None):
            with self.assertRaises(moves.MoveError):
                moves.restore(payload)


class MoveEndpointTests(BoardTestBase):
    def setUp(self):
        self.boss = get_user_model().objects.create_superuser("boss", "b@example.com", "pw")
        self.client.force_login(self.boss)
        self.entry = self.visit(MONDAY, assigned_crew=self.crew)

    def post(self, url_name, payload, client=None):
        return (client or self.client).post(reverse(url_name), json.dumps(payload), content_type="application/json")

    def test_move_succeeds_and_returns_undo_payload(self):
        r = self.post("schedule_move", {"entry": self.entry.pk, "delta_days": 2, "mode": "crews"})
        data = r.json()
        self.assertEqual((r.status_code, data["ok"]), (200, True))
        self.assertEqual(timezone.localtime(ScheduleEntry.objects.get(pk=self.entry.pk).starts_at).date(), MONDAY + timedelta(days=2))
        self.assertIn("summary", data)
        self.assertEqual(data["undo"]["id"], self.entry.pk)

    def test_move_is_recorded_in_the_visit_history(self):
        from django.contrib.admin.models import LogEntry

        self.post("schedule_move", {"entry": self.entry.pk, "delta_days": 1})
        self.assertTrue(LogEntry.objects.filter(object_id=str(self.entry.pk), change_message__contains="Schedule board").exists())

    def test_undo_roundtrip_through_http(self):
        data = self.post("schedule_move", {"entry": self.entry.pk, "delta_days": 2}).json()
        r = self.post("schedule_undo", data["undo"])
        self.assertEqual(r.json(), {"ok": True})
        self.entry.refresh_from_db()
        self.assertEqual(timezone.localtime(self.entry.starts_at).date(), MONDAY)

    def test_rule_violations_return_a_readable_400_and_change_nothing(self):
        tearoff = self.visit(MONDAY, kind="tearoff")
        r = self.post("schedule_move", {"entry": tearoff.pk, "lane": "deliveries", "from_lane": "attention"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Only material deliveries", r.json()["error"])

    def test_bad_input_is_handled(self):
        for payload in ({}, {"entry": 99999, "delta_days": 1}, {"entry": self.entry.pk, "delta_days": "2"},
                        {"entry": self.entry.pk, "delta_days": True}, {"entry": self.entry.pk, "delta_days": 1.5}):
            self.assertEqual(self.post("schedule_move", payload).status_code, 400, payload)
        r = self.client.post(reverse("schedule_move"), "{not json", content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(reverse("schedule_move")).status_code, 405)
        self.assertEqual(self.client.get(reverse("schedule_undo")).status_code, 405)

    def test_anonymous_users_are_redirected_to_login(self):
        self.client.logout()
        r = self.post("schedule_move", {"entry": self.entry.pk, "delta_days": 1})
        self.assertEqual(r.status_code, 302)

    def test_staff_without_permission_gets_403_and_nothing_changes(self):
        clerk = get_user_model().objects.create_user("clerk", password="pw", is_staff=True)
        self.client.force_login(clerk)
        r = self.post("schedule_move", {"entry": self.entry.pk, "delta_days": 1})
        self.assertEqual(r.status_code, 403)
        self.entry.refresh_from_db()
        self.assertEqual(timezone.localtime(self.entry.starts_at).date(), MONDAY)

    def test_change_permission_alone_cannot_create_a_rain_reschedule_copy(self):
        clerk = get_user_model().objects.create_user("clerk", password="pw", is_staff=True)
        clerk.user_permissions.add(Permission.objects.get(codename="change_scheduleentry"))
        clerk.user_permissions.add(Permission.objects.get(codename="view_scheduleentry"))
        self.client.force_login(clerk)
        rained = self.visit(MONDAY, assigned_crew=self.crew, status="rained_out")
        r = self.post("schedule_move", {"entry": rained.pk, "delta_days": 1})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(ScheduleEntry.objects.filter(rescheduled_from=rained).count(), 0)

    def test_board_page_exposes_what_the_script_needs(self):
        r = self.client.get(reverse("schedule_board") + "?start=2026-10-05")
        self.assertContains(r, f'data-entry="{self.entry.pk}"')
        self.assertContains(r, reverse("schedule_move"))
        self.assertContains(r, 'data-lane="emp:')


class RainOutTests(BoardTestBase):
    def setUp(self):
        self.boss = get_user_model().objects.create_superuser("boss", "b@example.com", "pw")
        self.client.force_login(self.boss)

    def post(self, payload, user_client=None):
        return (user_client or self.client).post(reverse("schedule_rain"), json.dumps(payload), content_type="application/json")

    def test_single_day_visit_becomes_rained_out(self):
        v = self.visit(MONDAY, assigned_crew=self.crew)
        result = moves.rain_out(MONDAY)
        v.refresh_from_db()
        self.assertEqual(v.status, "rained_out")
        self.assertEqual(result["created"], [])

    def test_only_weather_sensitive_live_visits_on_that_day(self):
        delivery = self.visit(MONDAY, kind="delivery")
        walk = self.visit(MONDAY, kind="walkthrough")
        done = self.visit(MONDAY, status="done")
        other_day = self.visit(MONDAY + timedelta(days=1))
        tear = self.visit(MONDAY, kind="tearoff")
        moves.rain_out(MONDAY)
        for e in (delivery, walk, done, other_day):
            e.refresh_from_db()
            self.assertNotEqual(e.status, "rained_out")
        tear.refresh_from_db()
        self.assertEqual(tear.status, "rained_out")

    def test_nothing_to_rain_out_raises(self):
        self.visit(MONDAY, kind="delivery")
        with self.assertRaises(moves.MoveError):
            moves.rain_out(MONDAY)

    def test_multi_day_middle_day_splits_into_three(self):
        v = self.visit(MONDAY, days=2, assigned_crew=self.crew)  # Mon 7am - Wed 3pm
        v.employees.set([self.a])
        tue = MONDAY + timedelta(days=1)
        result = moves.rain_out(tue)
        v.refresh_from_db()
        parts = list(ScheduleEntry.objects.filter(job=self.job).order_by("starts_at"))
        self.assertEqual(len(parts), 3)
        self.assertEqual([p.status for p in parts], ["planned", "rained_out", "planned"])
        self.assertEqual(timezone.localtime(parts[0].ends_at).date(), MONDAY)
        self.assertEqual(timezone.localtime(parts[1].starts_at).date(), tue)
        self.assertEqual(timezone.localtime(parts[1].ends_at).date(), tue)
        self.assertEqual(timezone.localtime(parts[2].starts_at).date(), MONDAY + timedelta(days=2))
        self.assertEqual(timezone.localtime(parts[2].ends_at), at(MONDAY + timedelta(days=2), 15))
        for p in parts:
            self.assertEqual(p.assigned_crew_id, self.crew.pk)
            self.assertEqual(list(p.employees.all()), [self.a])
        self.assertEqual(len(result["created"]), 2)

    def test_multi_day_first_and_last_day(self):
        first = self.visit(MONDAY, days=2)
        moves.rain_out(MONDAY)
        parts = list(ScheduleEntry.objects.filter(job=self.job).order_by("starts_at"))
        self.assertEqual([p.status for p in parts], ["rained_out", "planned"])
        self.assertEqual(timezone.localtime(parts[0].ends_at).date(), MONDAY)
        ScheduleEntry.objects.all().delete()
        last = self.visit(MONDAY, days=2)
        moves.rain_out(MONDAY + timedelta(days=2))
        parts = list(ScheduleEntry.objects.filter(job=self.job).order_by("starts_at"))
        self.assertEqual([p.status for p in parts], ["planned", "rained_out"])
        self.assertEqual(timezone.localtime(parts[1].ends_at), at(MONDAY + timedelta(days=2), 15))

    def test_rained_out_visit_no_longer_blocks_and_can_be_rescheduled(self):
        a = self.visit(MONDAY, assigned_crew=self.crew)
        b = self.visit(MONDAY, assigned_crew=self.crew)
        moves.rain_out(MONDAY, [a.pk])
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.status, b.status), ("rained_out", "planned"))
        self.assertEqual(moves.find_conflicts(b), [])
        r = moves.apply_move(a, delta_days=3)
        self.assertTrue(r["created"])

    def test_undo_restores_everything_including_splits(self):
        v = self.visit(MONDAY, days=2, assigned_crew=self.crew)
        simple = self.visit(MONDAY, kind="tearoff")
        before = ScheduleEntry.objects.count()
        result = moves.rain_out(MONDAY + timedelta(days=1))
        self.assertNotEqual(ScheduleEntry.objects.count(), before)
        moves.restore(result["undo"])
        self.assertEqual(ScheduleEntry.objects.count(), before)
        v.refresh_from_db(); simple.refresh_from_db()
        self.assertEqual(v.status, "planned")
        self.assertEqual(timezone.localtime(v.ends_at), at(MONDAY + timedelta(days=2), 15))
        self.assertEqual(simple.status, "planned")

    def test_endpoint_dry_run_changes_nothing(self):
        v = self.visit(MONDAY)
        r = self.post({"day": MONDAY.isoformat(), "dry_run": True}).json()
        self.assertTrue(r["ok"])
        self.assertEqual(len(r["visits"]), 1)
        v.refresh_from_db()
        self.assertEqual(v.status, "planned")

    def test_endpoint_rain_and_undo_roundtrip_and_history(self):
        from django.contrib.admin.models import LogEntry
        v = self.visit(MONDAY, days=1)
        data = self.post({"day": MONDAY.isoformat(), "entries": [v.pk]}).json()
        self.assertTrue(data["ok"])
        self.assertEqual(ScheduleEntry.objects.filter(job=self.job).count(), 2)
        self.assertTrue(LogEntry.objects.filter(change_message__contains="rained out").exists())
        r = self.client.post(reverse("schedule_undo"), json.dumps(data["undo"]), content_type="application/json")
        self.assertEqual(r.json(), {"ok": True})
        self.assertEqual(ScheduleEntry.objects.filter(job=self.job).count(), 1)

    def test_endpoint_bad_input_and_permissions(self):
        self.visit(MONDAY)
        for payload in ({}, {"day": "nope"}, {"day": MONDAY.isoformat(), "entries": "x"},
                        {"day": MONDAY.isoformat(), "entries": [True]}, {"day": (MONDAY + timedelta(days=30)).isoformat()}):
            self.assertEqual(self.post(payload).status_code, 400, payload)
        self.assertEqual(self.client.get(reverse("schedule_rain")).status_code, 405)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        c = self.client_class()
        c.force_login(viewer)
        self.assertEqual(self.post({"day": MONDAY.isoformat()}, c).status_code, 403)


from . import pipeline as pl  # noqa: E402
from .models import JobStageHistory, Note  # noqa: E402


class PipelineTestBase(TestCase):
    def setUp(self):
        self.s = {}
        for i, (key, label, applies) in enumerate([
            ("lead", "Lead", "both"), ("claim_filed", "Claim filed", "insurance"), ("estimate", "Estimate", "both"),
            ("contracted", "Contracted", "both"), ("scheduled", "Scheduled", "both"), ("complete", "Complete", "both"),
            ("invoiced", "Invoiced", "both"), ("paid", "Paid", "both"), ("lost", "Lost", "both"),
        ]):
            self.s[key] = StageDefinition.objects.create(key=key, label=label, applies_to=applies, sort_order=i)
        self.rep = Employee.objects.create(name="Sam Sales", role="sales")
        self.boss = get_user_model().objects.create_superuser("boss", "b@example.com", "pw")

    def job(self, stage="lead", name="Pat Customer", address="12 Oak St", job_type="retail", **kw):
        contact, _ = Contact.objects.get_or_create(name=name)
        site, _ = Property.objects.get_or_create(contact=contact, address=address, defaults={"city": "Little Rock"})
        return Job.objects.create(site=site, primary_contact=contact, stage=self.s[stage], job_type=job_type, **kw)

    def col(self, board, key):
        return next(c for c in board.columns if c.stage.key == key)


class PipelineBuildTests(PipelineTestBase):
    def test_columns_follow_stage_order_and_hide_closed_by_default(self):
        keys = [c.stage.key for c in pl.build_pipeline().columns]
        self.assertEqual(keys, ["lead", "claim_filed", "estimate", "contracted", "scheduled", "complete", "invoiced"])
        keys = [c.stage.key for c in pl.build_pipeline(show_closed=True).columns]
        self.assertEqual(keys[-2:], ["paid", "lost"])

    def test_cards_totals_and_open_value(self):
        self.job("estimate", contract_total_cents=500000)
        self.job("estimate", name="B", contract_total_cents=250000)
        self.job("paid", name="C", contract_total_cents=900000)
        b = pl.build_pipeline(show_closed=True)
        self.assertEqual((len(self.col(b, "estimate").cards), self.col(b, "estimate").total_cents), (2, 750000))
        self.assertEqual(b.open_value_cents, 750000)  # closed stages don't count as pipeline
        self.assertEqual(b.job_count, 3)

    def test_retail_filter_hides_insurance_only_columns_and_type_filter_applies(self):
        self.job("lead", job_type="retail")
        self.job("claim_filed", name="Ins", job_type="insurance")
        b = pl.build_pipeline(job_type="retail")
        self.assertNotIn("claim_filed", [c.stage.key for c in b.columns])
        self.assertEqual(b.job_count, 1)
        b = pl.build_pipeline(job_type="insurance")
        self.assertIn("claim_filed", [c.stage.key for c in b.columns])
        self.assertEqual(b.job_count, 1)

    def test_rep_and_search_filters(self):
        self.job("lead", name="Hayes", address="1 Elm", sales_rep=self.rep)
        self.job("lead", name="Rivera", address="2 Cedar")
        self.assertEqual(pl.build_pipeline(rep=str(self.rep.pk)).job_count, 1)
        self.assertEqual(pl.build_pipeline(rep="none").job_count, 1)
        self.assertEqual(pl.build_pipeline(q="rivera").job_count, 1)
        self.assertEqual(pl.build_pipeline(q="cedar").job_count, 1)
        self.assertEqual(pl.build_pipeline(q="J00").job_count, 2)
        self.assertEqual(pl.build_pipeline(q="zzz").job_count, 0)

    def test_days_in_stage_uses_latest_entry_and_flags_stale(self):
        j = self.job("lead")
        h = JobStageHistory.objects.create(job=j, to_stage=self.s["lead"])
        JobStageHistory.objects.filter(pk=h.pk).update(changed_at=timezone.now() - timedelta(days=20))
        card = self.col(pl.build_pipeline(), "lead").cards[0]
        self.assertEqual((card.days_in_stage, card.stale), (20, True))
        fresh = self.job("lead", name="Fresh")
        cards = self.col(pl.build_pipeline(), "lead").cards
        self.assertEqual([c.job.pk for c in cards], [j.pk, fresh.pk])  # stalest first
        self.assertFalse(cards[1].stale)

    def test_no_history_falls_back_to_created_date(self):
        j = self.job("lead")
        Job.objects.filter(pk=j.pk).update(created_at=timezone.now() - timedelta(days=30))
        self.assertEqual(self.col(pl.build_pipeline(), "lead").cards[0].days_in_stage, 30)

    def test_value_sort(self):
        a = self.job("lead", contract_total_cents=100)
        b = self.job("lead", name="B", contract_total_cents=900)
        ids = [c.job.pk for c in self.col(pl.build_pipeline(sort="value"), "lead").cards]
        self.assertEqual(ids, [b.pk, a.pk])


class PipelineMoveTests(PipelineTestBase):
    def test_move_changes_stage_and_logs_history(self):
        j = self.job("lead")
        r = pl.move_job(j, self.s["estimate"].pk, self.boss)
        j.refresh_from_db()
        self.assertEqual(j.stage, self.s["estimate"])
        h = JobStageHistory.objects.get(job=j)
        self.assertEqual((h.from_stage, h.to_stage, h.changed_by), (self.s["lead"], self.s["estimate"], self.boss))
        self.assertIn("Estimate", r["summary"])

    def test_same_stage_unknown_stage_and_track_mismatch_are_refused(self):
        j = self.job("lead", job_type="retail")
        for stage_id in (self.s["lead"].pk, 99999, self.s["claim_filed"].pk):
            with self.assertRaises(pl.PipelineError):
                pl.move_job(j, stage_id)
        j.refresh_from_db()
        self.assertEqual(j.stage, self.s["lead"])
        self.assertEqual(JobStageHistory.objects.count(), 0)

    def test_insurance_job_can_use_insurance_stage(self):
        j = self.job("lead", job_type="insurance")
        pl.move_job(j, self.s["claim_filed"].pk)

    def test_contracted_sets_sold_date_once_and_warns_without_total(self):
        j = self.job("estimate")
        r = pl.move_job(j, self.s["contracted"].pk)
        j.refresh_from_db()
        self.assertEqual(j.sold_at, timezone.localdate())
        self.assertTrue(any("contract total" in w for w in r["warnings"]))
        old = date(2026, 1, 2)
        j2 = self.job("estimate", name="Y", sold_at=old, contract_total_cents=1000)
        r = pl.move_job(j2, self.s["contracted"].pk)
        j2.refresh_from_db()
        self.assertEqual(j2.sold_at, old)
        self.assertEqual(r["warnings"], [])

    def test_complete_sets_completed_date(self):
        j = self.job("scheduled")
        pl.move_job(j, self.s["complete"].pk)
        j.refresh_from_db()
        self.assertEqual(j.completed_at, timezone.localdate())

    def test_scheduled_without_visits_and_invoiced_without_invoice_warn(self):
        j = self.job("contracted")
        r = pl.move_job(j, self.s["scheduled"].pk)
        self.assertTrue(any("schedule" in w for w in r["warnings"]))
        r = pl.move_job(j, self.s["invoiced"].pk)
        self.assertTrue(any("invoice" in w.lower() for w in r["warnings"]))
        j2 = self.job("contracted", name="Z")
        ScheduleEntry.objects.create(job=j2, kind="install", starts_at=at(MONDAY, 7), ends_at=at(MONDAY, 15))
        self.assertEqual(pl.move_job(j2, self.s["scheduled"].pk)["warnings"], [])

    def test_undo_restores_stage_dates_and_history(self):
        j = self.job("estimate")
        r = pl.move_job(j, self.s["contracted"].pk, self.boss)
        pl.undo_move(r["undo"])
        j.refresh_from_db()
        self.assertEqual((j.stage, j.sold_at), (self.s["estimate"], None))
        self.assertEqual(JobStageHistory.objects.count(), 0)

    def test_undo_refused_if_moved_again(self):
        j = self.job("lead")
        r = pl.move_job(j, self.s["estimate"].pk)
        pl.move_job(j, self.s["contracted"].pk)
        with self.assertRaises(pl.PipelineError):
            pl.undo_move(r["undo"])
        j.refresh_from_db()
        self.assertEqual(j.stage, self.s["contracted"])

    def test_undo_garbage_payloads(self):
        for bad in ({}, {"job": 1}, {"job": 99999, "from_stage": 1, "to_stage": 2, "sold_at": None, "completed_at": None}):
            with self.assertRaises(pl.PipelineError):
                pl.undo_move(bad)


class PipelineViewTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.j = self.job("lead", name="Hayes", contract_total_cents=1234500)

    def post(self, name, payload, client=None):
        return (client or self.client).post(reverse(name), json.dumps(payload), content_type="application/json")

    def test_page_renders_cards_and_money(self):
        r = self.client.get(reverse("pipeline_board"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Hayes")
        self.assertContains(r, "$12,345")

    def test_page_handles_garbage_filters(self):
        r = self.client.get(reverse("pipeline_board") + "?type=zzz&rep=abc&sort=bad&q=" + "x" * 500)
        self.assertEqual(r.status_code, 200)

    def test_move_and_undo_over_http_with_log_entry(self):
        from django.contrib.admin.models import LogEntry
        d = self.post("pipeline_move", {"job": self.j.pk, "stage": self.s["estimate"].pk}).json()
        self.assertTrue(d["ok"])
        self.j.refresh_from_db()
        self.assertEqual(self.j.stage, self.s["estimate"])
        self.assertTrue(LogEntry.objects.filter(object_id=str(self.j.pk), change_message__contains="Pipeline board").exists())
        self.assertTrue(self.post("pipeline_undo", d["undo"]).json()["ok"])
        self.j.refresh_from_db()
        self.assertEqual(self.j.stage, self.s["lead"])

    def test_bad_requests_and_permissions(self):
        for payload in ({}, {"job": self.j.pk}, {"job": self.j.pk, "stage": "x"}, {"job": self.j.pk, "stage": True},
                        {"job": 9999, "stage": self.s["estimate"].pk}, {"job": self.j.pk, "stage": self.s["claim_filed"].pk}):
            self.assertEqual(self.post("pipeline_move", payload).status_code, 400, payload)
        self.assertEqual(self.client.get(reverse("pipeline_move")).status_code, 405)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(codename__in=["view_job"]))
        c = self.client_class(); c.force_login(viewer)
        self.assertEqual(self.post("pipeline_move", {"job": self.j.pk, "stage": self.s["estimate"].pk}, c).status_code, 403)
        self.assertEqual(self.post("pipeline_undo", {}, c).status_code, 403)


class WholeDollarsTests(TestCase):
    def test_formats_and_rounds_cents(self):
        self.assertEqual(pl.whole_dollars(0), "0")
        self.assertEqual(pl.whole_dollars(1234500), "12,345")
        self.assertEqual(pl.whole_dollars(1234549), "12,345")
        self.assertEqual(pl.whole_dollars(1234550), "12,346")
        self.assertEqual(pl.whole_dollars(-250000), "-2,500")


class EntryDetailTests(BoardTestBase):
    def setUp(self):
        self.boss = get_user_model().objects.create_superuser("boss", "b@example.com", "pw")
        self.client.force_login(self.boss)
        self.job.primary_contact.phone = "501-555-0100"
        self.job.primary_contact.save()
        self.entry = self.visit(MONDAY, assigned_crew=self.crew, notes="Bring ladder")

    def get(self, pk=None, client=None):
        return (client or self.client).get(reverse("schedule_entry_detail", args=[pk or self.entry.pk]))

    def test_returns_what_the_panel_shows(self):
        d = self.get().json()
        self.assertTrue(d["ok"])
        self.assertEqual((d["kind"], d["status"], d["client"], d["phone"], d["crew"], d["notes"]),
                         ("Install", "Planned", "Pat Customer", "501-555-0100", "Crew A", "Bring ladder"))
        self.assertEqual(d["crew_members"], ["Lee Lead", "Al Laborer", "Bo Laborer"])
        self.assertIn("12 Oak St", d["address"])
        self.assertIn("Monday, October 5", d["when"])
        self.assertIn("7:00 AM - 3:00 PM", d["when"])
        self.assertTrue(d["rainable"] and d["can_edit"])
        self.assertTrue(d["edit_url"].startswith("/admin/core/scheduleentry/"))

    def test_unassigned_delivery_and_multi_day_labels(self):
        dv = self.visit(MONDAY, kind="delivery")
        d = self.get(dv.pk).json()
        self.assertEqual((d["crew"], d["people"], d["rainable"]), ("", [], False))
        multi = self.visit(MONDAY, days=2)
        self.assertIn(" to Wednesday", self.get(multi.pk).json()["when"])

    def test_missing_and_permissions(self):
        self.assertEqual(self.get(99999).status_code, 404)
        nobody = get_user_model().objects.create_user("n", "n@example.com", "pw", is_staff=True)
        c = self.client_class(); c.force_login(nobody)
        self.assertEqual(self.get(client=c).status_code, 403)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(codename__in=["view_scheduleentry"]))
        c2 = self.client_class(); c2.force_login(viewer)
        d = self.get(client=c2).json()
        self.assertEqual((d["ok"], d["can_edit"], d["rainable"]), (True, False, False))


class PipelineDetailTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.j = self.job("estimate", name="Hayes", job_type="retail", contract_total_cents=1234500, sales_rep=self.rep)
        Note.objects.create(job=self.j, body="Call after 4pm")
        JobStageHistory.objects.create(job=self.j, from_stage=self.s["lead"], to_stage=self.s["estimate"])

    def get(self, pk=None, client=None):
        return (client or self.client).get(reverse("pipeline_job_detail", args=[pk or self.j.pk]))

    def test_panel_data(self):
        d = self.get().json()
        self.assertTrue(d["ok"])
        self.assertEqual((d["client"], d["stage"], d["value"], d["rep"], d["notes"]), ("Hayes", "Estimate", "12,345", "Sam Sales", ["Call after 4pm"]))
        self.assertEqual(d["history"][0]["to"], "Estimate")
        labels = [s["label"] for s in d["stages"]]
        self.assertIn("Contracted", labels)
        self.assertNotIn("Claim filed", labels)  # insurance-only stage is not offered for a retail job
        self.assertIsNone(d["claim"])
        self.assertTrue(d["can_edit"])

    def test_insurance_job_offers_insurance_stages(self):
        ins = self.job("lead", name="Ins", job_type="insurance")
        self.assertIn("Claim filed", [s["label"] for s in self.get(ins.pk).json()["stages"]])

    def test_upcoming_visits_listed_and_cancelled_hidden(self):
        future = timezone.now() + timedelta(days=2)
        ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=future, ends_at=future + timedelta(hours=8))
        ScheduleEntry.objects.create(job=self.j, kind="tearoff", starts_at=future, ends_at=future + timedelta(hours=8), status="cancelled")
        v = self.get().json()["visits"]
        self.assertEqual(len(v), 1)
        self.assertTrue(v[0].startswith("Install:"))

    def test_missing_and_permissions(self):
        self.assertEqual(self.get(99999).status_code, 404)
        nobody = get_user_model().objects.create_user("n", "n@example.com", "pw", is_staff=True)
        c = self.client_class(); c.force_login(nobody)
        self.assertEqual(self.get(client=c).status_code, 403)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(codename__in=["view_job"]))
        c2 = self.client_class(); c2.force_login(viewer)
        self.assertEqual(self.get(client=c2).json()["can_edit"], False)


class StatusChangeTests(BoardTestBase):
    def setUp(self):
        self.boss = get_user_model().objects.create_superuser("boss", "b@example.com", "pw")
        self.client.force_login(self.boss)

    def post(self, payload, client=None):
        return (client or self.client).post(reverse("schedule_status"), json.dumps(payload), content_type="application/json")

    def test_allowed_transitions_and_summary(self):
        v = self.visit(MONDAY, assigned_crew=self.crew)
        for new, word in (("confirmed", "Confirmed"), ("in_progress", "Started"), ("done", "Marked done")):
            r = moves.set_status(ScheduleEntry.objects.get(pk=v.pk), new)
            self.assertTrue(r["summary"].startswith(word), r["summary"])
            self.assertEqual(ScheduleEntry.objects.get(pk=v.pk).status, new)

    def test_disallowed_transitions_are_refused(self):
        v = self.visit(MONDAY)
        for bad in ("rained_out", "bogus", "planned"):
            with self.assertRaises(moves.MoveError):
                moves.set_status(v, bad)
        done = self.visit(MONDAY, status="done")
        with self.assertRaises(moves.MoveError):
            moves.set_status(done, "cancelled")
        v.refresh_from_db()
        self.assertEqual(v.status, "planned")

    def test_cancel_restore_and_undo(self):
        v = self.visit(MONDAY, assigned_crew=self.crew)
        r = moves.set_status(v, "cancelled")
        self.assertEqual(ScheduleEntry.objects.get(pk=v.pk).status, "cancelled")
        moves.restore(r["undo"])
        self.assertEqual(ScheduleEntry.objects.get(pk=v.pk).status, "planned")
        moves.set_status(ScheduleEntry.objects.get(pk=v.pk), "cancelled")
        moves.set_status(ScheduleEntry.objects.get(pk=v.pk), "planned")  # Restore
        self.assertEqual(ScheduleEntry.objects.get(pk=v.pk).status, "planned")

    def test_rained_out_can_only_be_cancelled(self):
        v = self.visit(MONDAY, status="rained_out")
        self.assertEqual([a["status"] for a in moves.status_actions(v)], ["cancelled"])

    def test_warnings(self):
        a = self.visit(MONDAY, assigned_crew=self.crew, status="cancelled")
        self.visit(MONDAY, assigned_crew=self.crew)
        r = moves.set_status(a, "planned")
        self.assertTrue(any("Double-booked" in w for w in r["warnings"]))
        nobody = self.visit(MONDAY + timedelta(days=1))
        self.assertTrue(any("Nobody is assigned" in w for w in moves.set_status(nobody, "confirmed")["warnings"]))
        delivery = self.visit(MONDAY + timedelta(days=1), kind="delivery")
        self.assertEqual(moves.set_status(delivery, "confirmed")["warnings"], [])
        future = self.visit(timezone.localdate() + timedelta(days=5), assigned_crew=self.crew)
        self.assertTrue(any("future" in w for w in moves.set_status(future, "done")["warnings"]))

    def test_endpoint_roundtrip_history_and_errors(self):
        from django.contrib.admin.models import LogEntry
        v = self.visit(MONDAY, assigned_crew=self.crew)
        d = self.post({"entry": v.pk, "status": "confirmed"}).json()
        self.assertTrue(d["ok"])
        self.assertTrue(LogEntry.objects.filter(object_id=str(v.pk), change_message__contains="Confirmed").exists())
        self.assertTrue(self.client.post(reverse("schedule_undo"), json.dumps(d["undo"]), content_type="application/json").json()["ok"])
        v.refresh_from_db()
        self.assertEqual(v.status, "planned")
        for payload in ({}, {"entry": v.pk}, {"entry": v.pk, "status": 5}, {"entry": 9999, "status": "done"}, {"entry": v.pk, "status": "rained_out"}):
            self.assertEqual(self.post(payload).status_code, 400, payload)
        self.assertEqual(self.client.get(reverse("schedule_status")).status_code, 405)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(codename__in=["view_scheduleentry"]))
        c = self.client_class(); c.force_login(viewer)
        self.assertEqual(self.post({"entry": v.pk, "status": "done"}, c).status_code, 403)

    def test_detail_lists_actions_only_for_editors(self):
        v = self.visit(MONDAY)
        d = self.client.get(reverse("schedule_entry_detail", args=[v.pk])).json()
        self.assertEqual([a["status"] for a in d["actions"]], ["confirmed", "in_progress", "done", "cancelled"])
        self.assertTrue(d["actions"][-1]["danger"])
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(codename__in=["view_scheduleentry"]))
        c = self.client_class(); c.force_login(viewer)
        self.assertEqual(c.get(reverse("schedule_entry_detail", args=[v.pk])).json()["actions"], [])


from decimal import Decimal  # noqa: E402

from django.test import override_settings  # noqa: E402

from . import customers as cu  # noqa: E402
from .models import Communication, Invoice, InvoiceLine, MeasurementReport, Payment  # noqa: E402


class CustomerPageTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.j = self.job("contracted", name="Hayes", address="12 Oak St", contract_total_cents=1000000, sold_at=date(2026, 9, 1))
        self.contact = self.j.primary_contact
        self.contact.phone = "501-555-0100"
        self.contact.save()
        self.site = self.j.site

    def invoice(self, job, cents_, paid=0, status="sent"):
        inv = Invoice.objects.create(job=job, kind="final", status=status)
        InvoiceLine.objects.create(invoice=inv, description="Roof", quantity=1, unit_price_cents=cents_)
        if paid:
            Payment.objects.create(invoice=inv, method="check", amount_cents=paid, received_at=date(2026, 9, 5))
        return inv

    def test_money_formatting(self):
        self.assertEqual([cu.money(x) for x in (0, 5, 1234500, 1234567, -250)], ["0.00", "0.05", "12,345.00", "12,345.67", "-2.50"])

    def test_tiles_are_computed_from_invoices_and_payments(self):
        self.invoice(self.j, 600000, paid=250000)
        self.invoice(self.j, 999999, status="void")  # void invoices don't count
        lost = self.job("lost", name="Hayes", address="12 Oak St", contract_total_cents=777700, sold_at=date(2026, 8, 1))
        t = cu.build_customer(self.contact)["tiles"]
        self.assertEqual((t["jobs"], t["open"], t["sold"], t["invoiced"], t["collected"], t["balance"]), (2, 1, 1000000, 600000, 250000, 350000))

    def test_only_this_customers_data_is_included(self):
        other = self.job("lead", name="Other Person", address="9 Elm")
        self.invoice(other, 123400)
        Communication.objects.create(job=other, contact=other.primary_contact, channel="sms", direction="in", body="x", sent_at=timezone.now())
        d = cu.build_customer(self.contact)
        self.assertEqual([j.pk for j in d["jobs"]], [self.j.pk])
        self.assertEqual((d["tiles"]["invoiced"], d["comms"]), (0, []))

    def test_properties_group_their_jobs_and_latest_report(self):
        second = Property.objects.create(contact=self.contact, address="500 Lake Rd", city="Conway")
        j2 = Job.objects.create(site=second, primary_contact=self.contact, stage=self.s["lead"])
        MeasurementReport.objects.create(job=self.j, provider="eagleview", total_squares=Decimal("32.5"), predominant_pitch="6/12")
        rows = {r["prop"].pk: r for r in cu.build_customer(self.contact)["properties"]}
        self.assertEqual([j.pk for j in rows[self.site.pk]["jobs"]], [self.j.pk])
        self.assertEqual([j.pk for j in rows[second.pk]["jobs"]], [j2.pk])
        self.assertEqual(rows[self.site.pk]["report"].total_squares, Decimal("32.50"))
        self.assertIsNone(rows[second.pk]["report"])

    def test_schedule_splits_upcoming_and_past(self):
        now = timezone.now()
        ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=now + timedelta(days=2), ends_at=now + timedelta(days=2, hours=8))
        ScheduleEntry.objects.create(job=self.j, kind="tearoff", starts_at=now - timedelta(days=3), ends_at=now - timedelta(days=3) + timedelta(hours=8), status="done")
        ScheduleEntry.objects.create(job=self.j, kind="cleanup", starts_at=now + timedelta(days=4), ends_at=now + timedelta(days=4, hours=2), status="cancelled")
        d = cu.build_customer(self.contact)
        self.assertEqual([v.kind for v in d["upcoming"]], ["install"])
        self.assertEqual([v.kind for v in d["past"]], ["tearoff"])

    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_aerial_without_key_is_a_satellite_link(self):
        a = cu.aerial_for(self.site)
        self.assertEqual(a["embed_url"], "")
        self.assertIn("google.com/maps/search", a["link"])
        self.assertFalse(a["exact"])
        self.site.latitude, self.site.longitude = Decimal("34.746500"), Decimal("-92.289600")
        a = cu.aerial_for(self.site)
        self.assertIn("basemap=satellite", a["link"])
        self.assertIn("34.746500", a["link"])
        self.assertTrue(a["exact"])

    @override_settings(GOOGLE_MAPS_API_KEY="TESTKEY")
    def test_aerial_with_key_embeds_satellite(self):
        a = cu.aerial_for(self.site)
        self.assertIn("embed/v1/place", a["embed_url"])
        self.assertIn("key=TESTKEY", a["embed_url"])
        self.assertIn("maptype=satellite", a["embed_url"])
        self.assertIn("12%20Oak%20St", a["embed_url"])

    def test_page_renders_and_escapes(self):
        self.contact.name = "<script>alert(1)</script> Hayes"
        self.contact.save()
        r = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "<script>alert(1)</script>")
        self.assertContains(r, "&lt;script&gt;")
        self.assertContains(r, "12 Oak St")
        self.assertContains(r, "Open satellite view")

    def test_page_shows_balance_warning_and_links(self):
        self.invoice(self.j, 600000, paid=250000)
        r = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertContains(r, "3,500.00")
        self.assertContains(r, "outstanding")
        self.assertContains(r, f"primary_contact={self.contact.pk}")
        self.assertContains(r, reverse("admin:core_job_change", args=[self.j.pk]))

    def test_top_cards_are_links_to_the_jobs_and_invoices_lists(self):
        self.invoice(self.j, 600000, paid=250000)
        self.invoice(self.j, 999999, status="void")
        html = self.client.get(reverse("customer_page", args=[self.contact.pk])).content.decode()
        self.assertEqual(html.count('href="#jobs-card"'), 2)           # Jobs and Sold
        self.assertEqual(html.count('href="#invoices-card"'), 3)       # Invoiced, Collected, Balance due
        self.assertIn('id="jobs-card"', html)
        self.assertIn('id="invoices-card"', html)
        rows = cu.build_customer(self.contact)["invoice_rows"]
        self.assertEqual([(r["total"], r["paid"], r["balance"]) for r in rows], [(600000, 250000, 350000)])   # void is left out

    def test_money_cards_are_plain_without_invoice_permission(self):
        u = get_user_model().objects.create_user("viewer", "v@example.com", "pw", is_staff=True)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=["view_contact", "view_job", "view_property", "view_scheduleentry", "view_note"]))
        self.client.force_login(u)
        html = self.client.get(reverse("customer_page", args=[self.contact.pk])).content.decode()
        self.assertIn('href="#jobs-card"', html)
        self.assertNotIn('href="#invoices-card"', html)
        self.assertNotIn('id="invoices-card"', html)

    def test_comms_do_not_leak_into_the_admin_messages_banner(self):
        Communication.objects.create(job=self.j, contact=self.contact, channel="sms", direction="in", body="hi", sent_at=timezone.now())
        r = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertEqual(list(r.context["messages"]), [])
        self.assertEqual(len(r.context["comms"]), 1)

    def test_missing_and_permissions(self):
        self.assertEqual(self.client.get(reverse("customer_page", args=[99999])).status_code, 404)
        nobody = get_user_model().objects.create_user("n", "n@example.com", "pw", is_staff=True)
        c = self.client_class(); c.force_login(nobody)
        self.assertEqual(c.get(reverse("customer_page", args=[self.contact.pk])).status_code, 403)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(codename__in=["view_contact", "view_job", "view_property"]))
        c2 = self.client_class(); c2.force_login(viewer)
        r = c2.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Edit contact")
        self.assertNotContains(r, "+ New job")

    def test_contact_list_and_change_page_link_to_it(self):
        r = self.client.get(reverse("admin:core_contact_changelist"))
        self.assertContains(r, reverse("customer_page", args=[self.contact.pk]))
        r = self.client.get(reverse("admin:core_contact_change", args=[self.contact.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "customer-page")

    def test_panels_link_to_the_customer_page(self):
        d = self.client.get(reverse("pipeline_job_detail", args=[self.j.pk])).json()
        self.assertEqual(d["customer_url"], reverse("customer_page", args=[self.contact.pk]))
        v = ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=at(MONDAY, 7), ends_at=at(MONDAY, 15))
        d = self.client.get(reverse("schedule_entry_detail", args=[v.pk])).json()
        self.assertEqual(d["customer_url"], reverse("customer_page", args=[self.contact.pk]))


from io import StringIO  # noqa: E402
from unittest import mock  # noqa: E402
from urllib.error import URLError  # noqa: E402

from django.contrib.messages import get_messages  # noqa: E402
from django.core.management import call_command  # noqa: E402

from . import geocoding  # noqa: E402

CENSUS_HIT = {"result": {"addressMatches": [{"coordinates": {"x": -92.289600, "y": 34.746500}}]}}
CENSUS_MISS = {"result": {"addressMatches": []}}


class GeocodingTests(TestCase):
    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_census_hit_returns_six_decimal_coordinates(self):
        with mock.patch.object(geocoding, "_fetch_json", return_value=CENSUS_HIT) as f:
            self.assertEqual(geocoding.geocode_address("12 Oak St, Little Rock, AR"), (Decimal("34.746500"), Decimal("-92.289600")))
        self.assertIn("geocoding.geo.census.gov", f.call_args[0][0])
        self.assertIn("12+Oak+St", f.call_args[0][0])

    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_no_match_or_blank_address_returns_none(self):
        with mock.patch.object(geocoding, "_fetch_json", return_value=CENSUS_MISS):
            self.assertIsNone(geocoding.geocode_address("Nowhere Lane"))
        with mock.patch.object(geocoding, "_fetch_json") as f:
            self.assertIsNone(geocoding.geocode_address("   "))
            f.assert_not_called()

    @override_settings(GOOGLE_MAPS_API_KEY="K")
    def test_google_is_the_fallback_when_census_misses(self):
        google = {"status": "OK", "results": [{"geometry": {"location": {"lat": 35.1, "lng": -92.4}}}]}
        with mock.patch.object(geocoding, "_fetch_json", side_effect=[CENSUS_MISS, google]) as f:
            self.assertEqual(geocoding.geocode_address("1 Main"), (Decimal("35.100000"), Decimal("-92.400000")))
        self.assertIn("maps.googleapis.com", f.call_args_list[1][0][0])

    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_failures_never_raise(self):
        for bad in (URLError("offline"), TimeoutError(), ValueError("bad json")):
            with mock.patch.object(geocoding, "_fetch_json", side_effect=bad):
                self.assertIsNone(geocoding.geocode_address("1 Main"))
        with mock.patch.object(geocoding, "_fetch_json", return_value={"result": {"addressMatches": [{"coordinates": {}}]}}):
            self.assertIsNone(geocoding.geocode_address("1 Main"))

    def test_needs_geocode_rules(self):
        p = Property(address="1 Main", latitude=None, longitude=None)
        self.assertTrue(geocoding.needs_geocode(p, ["notes"]))                          # no coordinates yet
        p.latitude, p.longitude = Decimal("1"), Decimal("2")
        self.assertFalse(geocoding.needs_geocode(p, ["notes"]))                         # unrelated edit
        self.assertTrue(geocoding.needs_geocode(p, ["address"]))                        # address changed
        self.assertFalse(geocoding.needs_geocode(p, ["address", "latitude"]))           # hand-typed coordinates win
        p.latitude = None
        self.assertFalse(geocoding.needs_geocode(p, ["longitude"]))


class GeocodingAdminTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.contact = Contact.objects.create(name="Pat Customer")
        patcher = mock.patch.object(geocoding, "_fetch_json", return_value=CENSUS_HIT)
        self.fetch = patcher.start()
        self.addCleanup(patcher.stop)
        override = override_settings(GOOGLE_MAPS_API_KEY="")
        override.enable()
        self.addCleanup(override.disable)

    def add_payload(self, **kw):
        data = {"contact": self.contact.pk, "address": "12 Oak St", "city": "Little Rock", "state": "AR", "zip_code": "72201", "latitude": "", "longitude": "", "notes": ""}
        data.update(kw)
        return data

    def test_new_property_gets_coordinates(self):
        r = self.client.post(reverse("admin:core_property_add"), self.add_payload())
        self.assertEqual(r.status_code, 302)
        p = Property.objects.get(address="12 Oak St")
        self.assertEqual((p.latitude, p.longitude), (Decimal("34.746500"), Decimal("-92.289600")))
        self.assertIn("12 Oak St, Little Rock, AR 72201", self.fetch.call_args[0][0].replace("+", " ").replace("%2C", ","))

    def test_hand_typed_coordinates_are_kept_and_not_looked_up(self):
        self.client.post(reverse("admin:core_property_add"), self.add_payload(latitude="30.5", longitude="-90.5"))
        p = Property.objects.get(address="12 Oak St")
        self.assertEqual((p.latitude, p.longitude), (Decimal("30.500000"), Decimal("-90.500000")))
        self.fetch.assert_not_called()

    def test_editing_address_relocates_but_editing_notes_does_not(self):
        p = Property.objects.create(contact=self.contact, address="12 Oak St", city="Little Rock", state="AR", latitude=Decimal("1"), longitude=Decimal("2"))
        url = reverse("admin:core_property_change", args=[p.pk])
        base = self.add_payload(zip_code="", latitude="1", longitude="2")
        self.client.post(url, {**base, "notes": "dog in yard"})
        self.fetch.assert_not_called()
        self.client.post(url, {**base, "address": "99 Elm St"})
        self.assertEqual(self.fetch.call_count, 1)
        p.refresh_from_db()
        self.assertEqual(p.latitude, Decimal("34.746500"))

    def test_failed_lookup_still_saves_and_warns(self):
        self.fetch.return_value = CENSUS_MISS
        r = self.client.post(reverse("admin:core_property_add"), self.add_payload(address="Nowhere"), follow=True)
        self.assertTrue(Property.objects.filter(address="Nowhere", latitude__isnull=True).exists())
        self.assertTrue(any("find 'Nowhere' on the map" in str(m) for m in get_messages(r.wsgi_request)) or "find &#x27;Nowhere&#x27; on the map" in r.content.decode())

    def test_property_added_inline_on_a_contact_is_located(self):
        data = {
            "name": "Pat Customer", "phone": "", "email": "", "preferred_contact": "sms", "source": "", "hcp_id": "",
            "properties-TOTAL_FORMS": "1", "properties-INITIAL_FORMS": "0", "properties-MIN_NUM_FORMS": "0", "properties-MAX_NUM_FORMS": "1000",
            "properties-0-address": "7 Birch Ct", "properties-0-city": "Conway", "properties-0-state": "AR", "properties-0-zip_code": "72032",
            "properties-0-latitude": "", "properties-0-longitude": "", "properties-0-notes": "", "properties-0-contact": self.contact.pk,
        }
        r = self.client.post(reverse("admin:core_contact_change", args=[self.contact.pk]), data)
        self.assertEqual(r.status_code, 302, r.content.decode()[:2000] if r.status_code != 302 else "")
        p = Property.objects.get(address="7 Birch Ct")
        self.assertEqual(p.latitude, Decimal("34.746500"))


class GeocodeCommandTests(PipelineTestBase):
    def test_backfills_only_missing_and_reports_misses(self):
        c = Contact.objects.create(name="X")
        have = Property.objects.create(contact=c, address="1 Have", latitude=Decimal("1"), longitude=Decimal("2"))
        need = Property.objects.create(contact=c, address="2 Need", city="Conway", state="AR")
        miss = Property.objects.create(contact=c, address="3 Missing", city="Conway", state="AR")
        def fake(address):
            return (Decimal("35"), Decimal("-92")) if "2 Need" in address else None
        out = StringIO()
        with mock.patch.object(geocoding, "geocode_address", side_effect=fake), mock.patch("time.sleep"):
            call_command("geocode_properties", stdout=out)
        have.refresh_from_db(); need.refresh_from_db(); miss.refresh_from_db()
        self.assertEqual(have.latitude, Decimal("1.000000"))
        self.assertEqual(need.latitude, Decimal("35.000000"))
        self.assertIsNone(miss.latitude)
        self.assertIn("Located 1 of 2", out.getvalue())
        self.assertIn("3 Missing", out.getvalue())

    def test_nothing_to_do_message(self):
        out = StringIO()
        call_command("geocode_properties", stdout=out)
        self.assertIn("already has coordinates", out.getvalue())


class LogEntryTests(PipelineTestBase):
    """Logging notes and calls from the customer page and the side panels."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.j = self.job("estimate", name="Hayes", address="12 Oak St")
        self.contact = self.j.primary_contact
        self.url = reverse("log_add")

    def post(self, data, url=None):
        import json as _json
        return self.client.post(url or self.url, _json.dumps(data), content_type="application/json")

    def test_add_note(self):
        from .models import Note
        r = self.post({"type": "note", "body": "  Dog in back yard.  ", "job": self.j.pk})
        self.assertTrue(r.json()["ok"])
        n = Note.objects.get()
        self.assertEqual((n.body, n.job_id, n.author_id), ("Dog in back yard.", self.j.pk, self.boss.pk))
        self.assertEqual(r.json()["undo"], {"kind": "note", "id": n.pk})

    def test_note_needs_job_and_text(self):
        self.assertIn("job", self.post({"type": "note", "body": "x", "contact": self.contact.pk}).json()["error"].lower())
        self.assertIn("Write something", self.post({"type": "note", "body": "   ", "job": self.j.pk}).json()["error"])

    def test_calls_texts_emails_record_channel_direction_and_time(self):
        for typ, ch, d in [("call:in", "call", "in"), ("call:out", "call", "out"), ("sms:in", "sms", "in"), ("email:out", "email", "out")]:
            self.assertTrue(self.post({"type": typ, "body": "hi", "job": self.j.pk}).json()["ok"], typ)
            c = Communication.objects.latest("pk")
            self.assertEqual((c.channel, c.direction, c.contact_id, c.job_id), (ch, d, self.contact.pk, self.j.pk))
            self.assertLess(abs((timezone.now() - c.sent_at).total_seconds()), 30)

    def test_call_with_customer_only_and_empty_body_is_fine(self):
        self.assertTrue(self.post({"type": "call:out", "body": "", "contact": self.contact.pk, "job": None}).json()["ok"])
        c = Communication.objects.get()
        self.assertEqual((c.job_id, c.contact_id, c.body), (None, self.contact.pk, ""))

    def test_job_must_belong_to_the_customer(self):
        other = self.job("lead", name="Other", address="9 Elm")
        r = self.post({"type": "call:in", "body": "x", "contact": self.contact.pk, "job": other.pk})
        self.assertFalse(r.json()["ok"])
        self.assertEqual(Communication.objects.count(), 0)

    def test_bad_input_is_rejected_not_crashed(self):
        for data in [{}, {"type": "bogus"}, {"type": "note", "body": "x", "job": 99999}, {"type": "note", "body": "x", "job": True},
                     {"type": "note", "body": "x", "job": "1"}, {"type": "call:in", "contact": 99999}, {"type": "call:in"},
                     {"type": "note", "body": "x" * 5001, "job": self.j.pk}, {"type": "note", "body": 5, "job": self.j.pk}]:
            r = self.post(data)
            self.assertEqual(r.status_code, 400, data)
            self.assertFalse(r.json()["ok"])
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_permissions_are_per_kind(self):
        from django.contrib.auth.models import Permission
        clerk = get_user_model().objects.create_user("clerk", password="pw", is_staff=True)
        clerk.user_permissions.add(*Permission.objects.filter(codename__in=["add_note", "view_contact"]))
        self.client.force_login(clerk)
        self.assertTrue(self.post({"type": "note", "body": "ok", "job": self.j.pk}).json()["ok"])
        r = self.post({"type": "call:in", "body": "no", "job": self.j.pk})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(Communication.objects.count(), 0)
        page = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertIn(b'"note"', page.content)
        self.assertNotIn(b"call:in", page.content)

    def test_no_permissions_means_no_form_offered(self):
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        from django.contrib.auth.models import Permission
        viewer.user_permissions.add(Permission.objects.get(codename="view_contact"))
        self.client.force_login(viewer)
        page = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertNotContains(page, "Log a note or call")
        self.assertEqual(self.post({"type": "note", "body": "x", "job": self.j.pk}).status_code, 403)

    def test_undo_removes_only_recent_entries(self):
        from .models import Note
        n = self.post({"type": "note", "body": "oops", "job": self.j.pk}).json()["undo"]
        self.assertTrue(self.post(n, reverse("log_undo")).json()["ok"])
        self.assertEqual(Note.objects.count(), 0)
        self.assertTrue(self.post(n, reverse("log_undo")).json()["ok"])  # twice is harmless
        old = Note.objects.create(job=self.j, body="old")
        Note.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(hours=2))
        r = self.post({"kind": "note", "id": old.pk}, reverse("log_undo"))
        self.assertFalse(r.json()["ok"])
        self.assertEqual(Note.objects.count(), 1)
        self.assertFalse(self.post({"kind": "x", "id": 1}, reverse("log_undo")).json()["ok"])

    def test_entries_show_in_the_admin_history(self):
        from django.contrib.admin.models import LogEntry
        self.post({"type": "note", "body": "hello", "job": self.j.pk})
        self.assertEqual(LogEntry.objects.count(), 1)

    def test_panels_return_ids_and_a_merged_log_newest_first(self):
        from .models import Note
        Note.objects.create(job=self.j, body="first")
        Communication.objects.create(job=self.j, contact=self.contact, channel="call", direction="in", body="second", sent_at=timezone.now() + timedelta(minutes=1))
        v = self.client.get(reverse("pipeline_job_detail", args=[self.j.pk])).json()
        self.assertEqual((v["job_id"], v["contact_id"]), (self.j.pk, self.contact.pk))
        self.assertEqual([(i["type"], i["text"]) for i in v["log"]], [("Call", "second"), ("Note", "first")])
        self.assertEqual(v["log"][0]["dir"], "in")
        # the visit panel gets the same
        stamp = timezone.now() + timedelta(days=1)
        e = ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=stamp, ends_at=stamp + timedelta(hours=4))
        v2 = self.client.get(reverse("schedule_entry_detail", args=[e.pk])).json()
        self.assertEqual((v2["job_id"], v2["contact_id"], len(v2["log"])), (self.j.pk, self.contact.pk, 2))

    def test_new_entries_appear_on_the_customer_page(self):
        self.post({"type": "sms:out", "body": "Crew arrives 8am", "job": self.j.pk})
        self.post({"type": "note", "body": "Gate code 4411", "job": self.j.pk})
        page = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertContains(page, "Crew arrives 8am")
        self.assertContains(page, "Gate code 4411")
        self.assertContains(page, 'id="cp-live"')

    def test_boards_carry_the_log_settings(self):
        for name in ("schedule_board", "pipeline_board"):
            page = self.client.get(reverse(name))
            self.assertContains(page, 'id="bk-log"')
            self.assertContains(page, "Call - they called us")


class DirectoryTests(PipelineTestBase):
    """Customers page: parent/child rows and the smart search."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.hayes = self.job("estimate", name="Pat Hayes", address="12 Oak St")
        self.hayes.primary_contact.phone = "(501) 555-0142"
        self.hayes.primary_contact.email = "pat@example.com"
        self.hayes.primary_contact.save()
        self.hayes2 = self.job("contracted", name="Pat Hayes", address="40 Elm Ct")
        self.lee = self.job("lead", name="Dana Lee", address="9 Oak St")
        self.old = self.job("paid", name="Old Timer", address="1 Pine Rd")

    def names(self, **kw):
        return [c.name for c in dir_.build_directory(**kw).customers]

    def test_customers_are_parents_with_their_jobs_as_children(self):
        d = dir_.build_directory()
        hayes = next(c for c in d.customers if c.name == "Pat Hayes")
        self.assertEqual(sorted(j.number for j in hayes.jobs), sorted([self.hayes.job_number, self.hayes2.job_number]))
        self.assertEqual(d.total, 3)
        self.assertEqual(hayes.open_count, 2)
        self.assertEqual(next(c for c in d.customers if c.name == "Old Timer").open_count, 0)

    def test_search_by_name_address_job_number_email(self):
        self.assertEqual(self.names(q="hayes"), ["Pat Hayes"])
        self.assertEqual(sorted(self.names(q="oak")), ["Dana Lee", "Pat Hayes"])
        self.assertEqual(self.names(q=self.lee.job_number.lower()), ["Dana Lee"])
        self.assertEqual(self.names(q="pat@example"), ["Pat Hayes"])
        self.assertEqual(self.names(q="zzz"), [])

    def test_phone_matches_whatever_the_formatting(self):
        for q in ("5015550142", "501-555-0142", "555 0142", "(501) 555"):
            self.assertEqual(self.names(q=q), ["Pat Hayes"], q)
        self.assertEqual(self.names(q="99"), [])          # too short to count as a phone fragment, and nothing else has it

    def test_all_words_must_match_somewhere_on_the_customer(self):
        self.assertEqual(self.names(q="hayes elm"), ["Pat Hayes"])
        self.assertEqual(self.names(q="lee elm"), [])
        self.assertEqual(self.names(q="HAYES   oak"), ["Pat Hayes"])   # case and spacing don't matter

    def test_claim_number_finds_the_customer_and_marks_the_job(self):
        from .models import InsuranceClaim
        InsuranceClaim.objects.create(job=self.lee, carrier="State Farm", claim_number="CL-778899")
        d = dir_.build_directory(q="778899")
        self.assertEqual([c.name for c in d.customers], ["Dana Lee"])
        self.assertTrue(d.customers[0].jobs[0].hit)

    def test_matching_job_is_highlighted_and_customer_opens(self):
        d = dir_.build_directory(q="elm")
        c = d.customers[0]
        self.assertEqual([j.number for j in c.jobs if j.hit], [self.hayes2.job_number])
        self.assertTrue(c.child_hit and c.expanded)

    def test_name_only_match_is_collapsed_when_there_are_many_results(self):
        for i in range(12):
            self.job("lead", name=f"Smith {i}", address=f"{i} Birch Ln")
        d = dir_.build_directory(q="smith")
        self.assertEqual(d.total, 12)
        self.assertFalse(d.all_open)
        self.assertFalse(any(c.expanded for c in d.customers))
        self.assertTrue(dir_.build_directory(q="hayes").all_open)   # few results: open them all

    def test_best_matches_rank_first(self):
        church = self.job("lead", name="Oak Ridge Church", address="500 Main")
        long_ago = timezone.now() - timedelta(days=700)          # least recent, so only the ranking can put it first
        Job.objects.filter(pk=church.pk).update(created_at=long_ago)
        Contact.objects.filter(pk=church.primary_contact_id).update(created_at=long_ago)
        self.assertEqual(self.names(q="oak")[0], "Oak Ridge Church")    # name starts with it, beats an address hit
        self.assertEqual(self.names(q="oak")[1:], ["Dana Lee", "Pat Hayes"])   # then the rest, most recent first

    def test_upcoming_visits_listed_under_the_job_and_filter_works(self):
        stamp = timezone.now() + timedelta(days=2)
        ScheduleEntry.objects.create(job=self.hayes, kind="install", starts_at=stamp, ends_at=stamp + timedelta(hours=6))
        ScheduleEntry.objects.create(job=self.lee, kind="tearoff", status="done", starts_at=stamp, ends_at=stamp + timedelta(hours=6))
        past = timezone.now() - timedelta(days=3)
        ScheduleEntry.objects.create(job=self.lee, kind="inspection", starts_at=past, ends_at=past + timedelta(hours=1))
        d = dir_.build_directory()
        hayes = next(c for c in d.customers if c.name == "Pat Hayes")
        job = next(j for j in hayes.jobs if j.id == self.hayes.pk)
        self.assertEqual([v.kind for v in job.visits], ["Install"])
        self.assertTrue(hayes.next_visit)
        self.assertEqual(next(c for c in d.customers if c.name == "Dana Lee").next_visit, "")   # done/past visits don't count
        self.assertEqual(self.names(upcoming_only=True), ["Pat Hayes"])

    def test_open_filter_hides_customers_with_only_closed_jobs(self):
        self.assertNotIn("Old Timer", self.names(open_only=True))
        self.assertIn("Old Timer", self.names())

    def test_property_without_a_job_still_shows(self):
        Property.objects.create(contact=self.lee.primary_contact, address="77 Spare Ln", city="Little Rock")
        c = next(c for c in dir_.build_directory().customers if c.name == "Dana Lee")
        self.assertEqual(c.empty_properties, ["77 Spare Ln, Little Rock"])
        self.assertEqual(self.names(q="spare"), ["Dana Lee"])

    def test_customer_with_nothing_yet(self):
        Contact.objects.create(name="Brand New")
        self.assertIn("Brand New", self.names(q="brand"))

    def test_paging_and_sorting(self):
        for i in range(5):
            Contact.objects.create(name=f"Zed {i}")
        d = dir_.build_directory(per_page=3, sort="name")
        self.assertEqual((d.total, d.pages, len(d.customers)), (8, 3, 3))
        self.assertEqual([c.name for c in d.customers], sorted(c.name for c in d.customers))
        self.assertEqual(dir_.build_directory(per_page=3, page=99).page, 3)       # out-of-range page is clamped
        self.assertEqual(dir_.build_directory(per_page=3, page=-4).page, 1)

    def test_view_renders_and_is_permissioned(self):
        r = self.client.get(reverse("customer_directory"), {"q": "oak", "page": "abc"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Pat Hayes")
        self.assertContains(r, 'class="cd-job hit"')
        self.assertContains(r, 'id="cd-live"')
        nobody = get_user_model().objects.create_user("n", "n@example.com", "pw", is_staff=True)
        self.client.force_login(nobody)
        self.assertEqual(self.client.get(reverse("customer_directory")).status_code, 403)

    def test_html_in_data_is_escaped(self):
        Contact.objects.create(name="<script>alert(1)</script>")
        r = self.client.get(reverse("customer_directory"), {"q": "script"})
        self.assertNotContains(r, "<script>alert(1)</script>")

    def test_admin_searches_reach_addresses_and_job_numbers(self):
        r = self.client.get(reverse("admin:core_contact_changelist"), {"q": "Elm Ct"})
        self.assertContains(r, "Pat Hayes")
        r = self.client.get(reverse("admin:core_contact_changelist"), {"q": self.lee.job_number})
        self.assertContains(r, "Dana Lee")
        stamp = timezone.now() + timedelta(days=1)
        ScheduleEntry.objects.create(job=self.lee, kind="install", starts_at=stamp, ends_at=stamp + timedelta(hours=4))
        r = self.client.get(reverse("admin:core_scheduleentry_changelist"), {"q": "9 Oak"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, self.lee.job_number)
        r = self.client.get(reverse("admin:core_scheduleentry_changelist"), {"q": "Hayes"})
        self.assertNotContains(r, self.lee.job_number)


class VisitListBase(PipelineTestBase):
    """Shared setup and helpers for the visit list tests."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.crew_a = Crew.objects.create(name="Crew A")
        self.crew_b = Crew.objects.create(name="Crew B")
        self.hayes = self.job("contracted", name="Pat Hayes", address="12 Oak St")
        self.hayes.primary_contact.phone = "(501) 555-0142"
        self.hayes.primary_contact.save()
        self.hayes2 = self.job("scheduled", name="Pat Hayes", address="40 Elm Ct")
        self.lee = self.job("scheduled", name="Dana Lee", address="9 Oak St")
        self.n = timezone.now().replace(hour=12, minute=0, second=0, microsecond=0)

    def visit(self, job, kind="install", days=1, hours=6, crew=None, **kw):
        s = self.n + timedelta(days=days)
        return ScheduleEntry.objects.create(job=job, kind=kind, starts_at=s, ends_at=s + timedelta(hours=hours), assigned_crew=crew, **kw)

    def build(self, **kw):
        return vl.build_visit_list(**kw)

    def names(self, **kw):
        return [c.name for c in self.build(**kw).customers]


class VisitListTests(VisitListBase):
    """Visit list: customers -> jobs -> visits."""

    def test_visits_group_under_job_under_customer(self):
        self.visit(self.hayes, "tearoff", 1, crew=self.crew_a)
        self.visit(self.hayes, "install", 2, crew=self.crew_a)
        self.visit(self.hayes2, "inspection", 3, crew=self.crew_b)
        self.visit(self.lee, "install", 4, crew=self.crew_b)
        v = self.build()
        self.assertEqual((v.total_customers, v.total_visits), (2, 4))
        hayes = next(c for c in v.customers if c.name == "Pat Hayes")
        self.assertEqual((hayes.visit_count, len(hayes.jobs)), (3, 2))
        j1 = next(j for j in hayes.jobs if j.id == self.hayes.pk)
        self.assertEqual([i.kind for i in j1.visits], ["Tear-off", "Install"])        # oldest first inside a job

    def test_default_hides_done_cancelled_and_past(self):
        self.visit(self.hayes, "tearoff", 1, crew=self.crew_a, status="done")
        self.visit(self.hayes, "install", 2, crew=self.crew_a, status="cancelled")
        self.visit(self.hayes, "cleanup", -3, crew=self.crew_a)
        keep = self.visit(self.hayes, "walkthrough", 5, crew=self.crew_a, status="confirmed")
        v = self.build()
        self.assertEqual([i.id for c in v.customers for j in c.jobs for i in j.visits], [keep.pk])

    def test_when_and_status_filters(self):
        past = self.visit(self.hayes, "cleanup", -3, crew=self.crew_a)
        done = self.visit(self.hayes, "tearoff", 1, crew=self.crew_a, status="done")
        rained = self.visit(self.hayes, "install", 2, crew=self.crew_a, status="rained_out")
        ids = lambda **kw: sorted(i.id for c in self.build(**kw).customers for j in c.jobs for i in j.visits)
        self.assertEqual(ids(when="past", status="all"), [past.pk])
        self.assertEqual(ids(when="all", status="all"), sorted([past.pk, done.pk, rained.pk]))
        self.assertEqual(ids(when="upcoming", status="done"), [done.pk])
        self.assertEqual(ids(when="upcoming", status="rained_out"), [rained.pk])
        self.assertEqual(ids(when="nonsense", status="nonsense"), ids())      # bad values fall back to defaults

    def test_kind_filter(self):
        self.visit(self.hayes, "tearoff", 1, crew=self.crew_a)
        self.visit(self.lee, "install", 2, crew=self.crew_a)
        self.assertEqual(self.names(kind="install"), ["Dana Lee"])
        self.assertEqual(len(self.names(kind="bogus")), 2)

    def test_unassigned_flag_and_filter(self):
        self.visit(self.hayes, "install", 1)                                   # nobody on it
        self.visit(self.hayes, "delivery", 1)                                  # deliveries never need a crew
        self.visit(self.lee, "install", 2, crew=self.crew_a)
        emp = Employee.objects.create(name="Solo Sam", role="laborer")
        e = self.visit(self.hayes2, "cleanup", 3)
        e.employees.add(emp)                                                    # an individual counts as assigned
        v = self.build()
        hayes = next(c for c in v.customers if c.name == "Pat Hayes")
        self.assertEqual((v.unassigned_total, hayes.unassigned_count), (1, 1))
        self.assertEqual(self.names(needs_assignment=True), ["Pat Hayes"])
        only = self.build(needs_assignment=True)
        self.assertEqual(only.total_visits, 1)

    def test_sub_and_people_show_in_who(self):
        sub = Subcontractor.objects.create(company="Ace Roofing")
        self.visit(self.lee, "install", 1, assigned_subcontractor=sub)
        emp = Employee.objects.create(name="Pat Nolan", role="crew_lead")
        e = self.visit(self.hayes, "cleanup", 2, crew=self.crew_a)
        e.employees.add(emp)
        v = self.build()
        who = {i.kind: i.who for c in v.customers for j in c.jobs for i in j.visits}
        self.assertEqual(who["Install"], "Ace Roofing (sub)")
        self.assertEqual(who["Cleanup"], "Crew A + Pat Nolan")

    def test_search_narrows_visits_not_just_customers(self):
        self.visit(self.hayes, "tearoff", 1, crew=self.crew_a)
        self.visit(self.hayes, "install", 2, crew=self.crew_b)
        self.visit(self.lee, "install", 3, crew=self.crew_a)
        got = lambda q: sorted((c.name, i.kind) for c in self.build(q=q).customers for j in c.jobs for i in j.visits)
        self.assertEqual(got("hayes install"), [("Pat Hayes", "Install")])
        self.assertEqual(got("crew b"), [("Pat Hayes", "Install")])
        self.assertEqual(got("crew a tear"), [("Pat Hayes", "Tear-off")])
        self.assertEqual(got("oak"), sorted([("Pat Hayes", "Tear-off"), ("Pat Hayes", "Install"), ("Dana Lee", "Install")]))
        self.assertEqual(got("elm"), [])
        self.assertEqual(got("5015550142"), sorted([("Pat Hayes", "Tear-off"), ("Pat Hayes", "Install")]))
        self.assertEqual(got(self.lee.job_number.lower()), [("Dana Lee", "Install")])

    def test_search_unassigned_word_finds_open_visits(self):
        self.visit(self.hayes, "install", 1)
        self.visit(self.lee, "install", 2, crew=self.crew_a)
        self.assertEqual(self.names(q="unassigned"), ["Pat Hayes"])

    def test_sorting(self):
        self.visit(self.lee, "install", 1, crew=self.crew_a)
        self.visit(self.hayes, "install", 5, crew=self.crew_a)
        self.assertEqual(self.names(), ["Dana Lee", "Pat Hayes"])                       # soonest first
        self.assertEqual(self.names(sort="name"), ["Dana Lee", "Pat Hayes"])
        ScheduleEntry.objects.filter(job=self.hayes).update(created_at=timezone.now() + timedelta(hours=1))
        self.assertEqual(self.names(sort="added"), ["Pat Hayes", "Dana Lee"])
        self.visit(self.lee, "cleanup", -9, crew=self.crew_a)
        self.visit(self.hayes, "cleanup", -2, crew=self.crew_a)
        self.assertEqual(self.names(when="past"), ["Pat Hayes", "Dana Lee"])            # looking back: most recent first

    def test_multi_day_visit_text_and_paging(self):
        self.visit(self.lee, "install", 1, hours=30, crew=self.crew_a)
        t = self.build().customers[0].jobs[0].visits[0].when
        self.assertIn(" to ", t)
        for i in range(5):
            self.visit(self.job("lead", name=f"Zed {i}", address=f"{i} Birch"), "inspection", 10 + i, crew=self.crew_a)
        d = self.build(per_page=2)
        self.assertEqual((d.total_customers, d.pages, len(d.customers)), (6, 3, 2))
        self.assertEqual(self.build(per_page=2, page=99).page, 3)

    def test_few_customers_open_automatically(self):
        self.visit(self.lee, "install", 1, crew=self.crew_a)
        self.assertTrue(self.build().customers[0].expanded)
        for i in range(12):
            self.visit(self.job("lead", name=f"Zed {i}", address=f"{i} Birch"), "inspection", 10 + i, crew=self.crew_a)
        self.assertFalse(any(c.expanded for c in self.build().customers))

    def test_view_renders_and_is_permissioned(self):
        self.visit(self.hayes, "install", 1)
        r = self.client.get(reverse("visit_list"), {"q": "hayes", "page": "x", "when": "zzz"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Nobody assigned")
        self.assertContains(r, 'id="cd-live"')
        self.assertContains(r, reverse("admin:core_scheduleentry_changelist"))          # table view stays one click away
        nobody = get_user_model().objects.create_user("n", "n@example.com", "pw", is_staff=True)
        self.client.force_login(nobody)
        self.assertEqual(self.client.get(reverse("visit_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("schedule_board")).status_code, 403)       # the boards list every customer and visit
        self.assertEqual(self.client.get(reverse("pipeline_board")).status_code, 403)

    def test_view_hides_edit_links_without_change_permission(self):
        from django.contrib.auth.models import Permission
        self.visit(self.hayes, "install", 1, crew=self.crew_a)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_scheduleentry"))
        self.client.force_login(viewer)
        r = self.client.get(reverse("visit_list"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, ">Edit<")
        self.assertContains(r, ">Schedule<")

    def test_sidebar_visit_list_points_at_the_new_page(self):
        r = self.client.get(reverse("visit_list"))
        self.assertContains(r, 'href="' + reverse("visit_list") + '"')

    def test_html_in_notes_and_names_is_escaped(self):
        self.visit(self.lee, "install", 1, crew=self.crew_a, notes="<b>gate</b>")
        r = self.client.get(reverse("visit_list"))
        self.assertNotContains(r, "<b>gate</b>")
        self.assertContains(r, "&lt;b&gt;gate&lt;/b&gt;")


class VisitListStatusButtonTests(VisitListBase):
    """Quick status buttons on visit lines (reuse the schedule board's status rules and endpoint)."""

    def test_each_visit_carries_the_actions_its_status_allows(self):
        self.visit(self.hayes, "install", 1, crew=self.crew_a)
        self.visit(self.hayes, "tearoff", 2, crew=self.crew_a, status="confirmed")
        self.visit(self.lee, "install", 3, crew=self.crew_a, status="in_progress")
        got = {i.status_key: [a["status"] for a in i.actions] for c in self.build().customers for j in c.jobs for i in j.visits}
        self.assertEqual(got["planned"], ["confirmed", "in_progress", "done", "cancelled"])
        self.assertEqual(got["confirmed"], ["in_progress", "done", "planned", "cancelled"])
        self.assertEqual(got["in_progress"], ["done", "confirmed", "cancelled"])
        self.visit(self.lee, "cleanup", 4, crew=self.crew_a, status="done")
        self.visit(self.lee, "punch_list", 5, crew=self.crew_a, status="rained_out")
        self.visit(self.lee, "walkthrough", 6, crew=self.crew_a, status="cancelled")
        every = {i.status_key: [(a["status"], a["label"]) for a in i.actions] for c in self.build(status="all").customers for j in c.jobs for i in j.visits}
        self.assertEqual(every["done"], [("in_progress", "Reopen")])
        self.assertEqual(every["cancelled"], [("planned", "Restore")])
        self.assertEqual(every["rained_out"], [("cancelled", "Cancel visit")])      # rained out only via the rain-out flow

    def test_buttons_render_for_editors_only(self):
        from django.contrib.auth.models import Permission
        e = self.visit(self.hayes, "install", 1, crew=self.crew_a)
        r = self.client.get(reverse("visit_list"))
        self.assertContains(r, f'data-visit="{e.pk}"')
        self.assertContains(r, 'data-status="confirmed"')
        self.assertContains(r, 'data-danger="1"')
        self.assertContains(r, reverse("schedule_status"))
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_scheduleentry"))
        self.client.force_login(viewer)
        r = self.client.get(reverse("visit_list"))
        self.assertNotContains(r, "data-visit=")
        self.assertNotContains(r, "vl-act\"")

    def test_status_endpoint_round_trip_from_the_list(self):
        import json as _json
        e = self.visit(self.hayes, "install", 1)          # nobody assigned
        r = self.client.post(reverse("schedule_status"), _json.dumps({"entry": e.pk, "status": "confirmed"}), content_type="application/json").json()
        self.assertTrue(r["ok"])
        self.assertIn("Nobody is assigned to this visit yet.", r["warnings"])
        e.refresh_from_db()
        self.assertEqual(e.status, "confirmed")
        r2 = self.client.post(reverse("schedule_undo"), _json.dumps(r["undo"]), content_type="application/json").json()
        self.assertTrue(r2["ok"])
        e.refresh_from_db()
        self.assertEqual(e.status, "planned")

    def test_page_works_without_the_logging_settings(self):
        r = self.client.get(reverse("visit_list"))
        self.assertContains(r, 'id="bk-log"')


# ==========================================================================
# Branding
# ==========================================================================
import shutil
import tempfile

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from . import branding
from .models import BrandSettings
from .models import REMINDER_DEFAULT

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7\x9a\xa0\xa0\x00\x00\x00\x00IEND\xaeB`\x82")


class BrandColorTests(TestCase):
    def test_presets_all_keep_white_text_readable(self):
        for name, color in branding.PRESETS:
            self.assertGreaterEqual(branding.contrast_with_white(color), branding.MIN_CONTRAST, name)
            branding.validate_brand_color(color)

    def test_stock_color_is_one_of_the_presets(self):
        self.assertIn(branding.STOCK_COLOR, [c for _, c in branding.PRESETS])

    def test_contrast_math(self):
        self.assertAlmostEqual(branding.contrast_with_white("#000000"), 21.0, places=1)
        self.assertAlmostEqual(branding.contrast_with_white("#ffffff"), 1.0, places=1)

    def test_validator_rejects_bad_and_too_light_colors(self):
        for bad in ["red", "#12", "#12345g", "7c3aed", "", None, "#7c3aed;}", "#ffeb3b", "#ffffff", "#a5d6a7"]:
            with self.assertRaises(ValidationError, msg=repr(bad)):
                branding.validate_brand_color(bad)
        for good in ["#7c3aed", "#7C3AED", "#000000", "#b91c1c"]:
            branding.validate_brand_color(good)

    def test_palette_is_eleven_valid_shades_with_the_chosen_color_at_600(self):
        for _, color in branding.PRESETS + [("custom", "#0b3d2e"), ("custom", "#8b1a1a")]:
            p = branding.palette(color)
            self.assertEqual(list(p), branding.WEIGHTS)
            self.assertEqual(p["600"], color.lower())
            for v in p.values():
                self.assertRegex(v, r"^#[0-9a-f]{6}$")
            lums = [branding._luminance(p[w]) for w in branding.WEIGHTS]
            self.assertEqual(lums, sorted(lums, reverse=True), f"{color}: shades should go light to dark")
            self.assertGreater(lums[0], 0.8)           # 50 is near white
            self.assertLess(lums[-1], 0.05)            # 950 is near black


class BrandSettingsTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self._media = tempfile.mkdtemp()
        self._ov = override_settings(MEDIA_ROOT=self._media)
        self._ov.enable()
        self.client.force_login(self.boss)

    def tearDown(self):
        self._ov.disable()
        shutil.rmtree(self._media, ignore_errors=True)
        super().tearDown()

    def save_brand(self, **kw):
        b = BrandSettings.objects.filter(pk=1).first() or BrandSettings()
        for k, v in kw.items():
            setattr(b, k, v)
        b.save()
        return b

    def png(self, name="logo.png"):
        return SimpleUploadedFile(name, PNG, content_type="image/png")

    def test_stock_defaults_before_anything_is_saved(self):
        self.assertFalse(BrandSettings.objects.exists())
        self.assertEqual((branding.site_title(), branding.site_icon(), branding.site_logo()), ("Topside", None, None))
        self.assertEqual(branding.primary_palette()["600"], branding.STOCK_COLOR)
        self.assertIn("brand/favicon.svg", branding.site_favicons()[0]["href"])
        page = self.client.get(reverse("admin:index"))
        self.assertContains(page, "--color-primary-600: rgb(124, 58, 237)")

    def test_brand_color_reaches_every_page(self):
        self.save_brand(primary_color="#15803d")
        for name in ("admin:index", "customer_directory", "visit_list", "pipeline_board", "schedule_board"):
            page = self.client.get(reverse(name))
            self.assertContains(page, "--color-primary-600: rgb(21, 128, 61)", msg_prefix=name)
        self.assertNotContains(self.client.get(reverse("admin:index")), "--color-primary-600: rgb(124, 58, 237)")

    def test_company_name_in_title_and_sidebar(self):
        self.save_brand(company_name="Ridgeline Roofing")
        page = self.client.get(reverse("admin:index"))
        self.assertContains(page, "Ridgeline Roofing")
        self.assertNotContains(page, "Topside")

    def test_uploaded_icon_and_logo_show_up(self):
        self.save_brand(icon=self.png("mark.png"))
        page = self.client.get(reverse("admin:index"))
        self.assertContains(page, "/media/brand/mark")
        self.save_brand(logo=self.png("wide.png"), logo_dark=self.png("wide-dark.png"))
        page = self.client.get(reverse("admin:index"))
        self.assertContains(page, "/media/brand/wide.png")
        self.assertContains(page, "/media/brand/wide-dark")                    # dark variant used when given
        both = branding.site_logo(None)
        self.assertEqual(set(both), {"light", "dark"})
        self.assertIn("wide-dark", both["dark"])
        self.assertNotIn("wide-dark", both["light"])

    def test_icon_alone_is_used_for_both_themes(self):
        self.save_brand(icon=self.png("mark.png"))
        icon = branding.site_icon(None)
        self.assertIsInstance(icon, str)                       # a single URL: Unfold uses it in light and dark
        self.assertIn("/media/brand/mark", icon)

    def test_uploaded_favicon_replaces_the_stock_one(self):
        self.save_brand(favicon=self.png("fav.png"))
        self.assertContains(self.client.get(reverse("admin:index")), "/media/brand/fav")

    def test_stock_favicon_is_drawn_in_the_brand_color(self):
        self.save_brand(primary_color="#b91c1c")
        r = self.client.get(reverse("brand_favicon"))
        self.assertEqual(r["Content-Type"], "image/svg+xml")
        self.assertIn(b'fill="#b91c1c"', r.content)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("brand_favicon")).status_code, 200)    # public

    def test_only_one_record_ever(self):
        BrandSettings(company_name="A").save()
        BrandSettings(company_name="B").save()
        self.assertEqual((BrandSettings.objects.count(), BrandSettings.objects.get().company_name), (1, "B"))

    def test_color_is_normalized_to_lowercase(self):
        self.assertEqual(self.save_brand(primary_color="#7C3AED").primary_color, "#7c3aed")

    def test_admin_list_opens_the_single_record_and_add_is_blocked(self):
        r = self.client.get(reverse("admin:core_brandsettings_changelist"))
        self.assertRedirects(r, reverse("admin:core_brandsettings_change", args=[1]), fetch_redirect_response=False)
        self.assertEqual(BrandSettings.objects.count(), 1)
        self.assertEqual(self.client.get(reverse("admin:core_brandsettings_add")).status_code, 403)
        self.assertEqual(self.client.post(reverse("admin:core_brandsettings_delete", args=[1]), {"post": "yes"}).status_code, 403)
        page = self.client.get(reverse("admin:core_brandsettings_change", args=[1]))
        self.assertContains(page, "Your shades")
        self.assertContains(page, 'class="bc-preset"', count=len(branding.PRESETS))

    def test_admin_form_saves_name_and_color(self):
        self.client.get(reverse("admin:core_brandsettings_changelist"))
        r = self.client.post(reverse("admin:core_brandsettings_change", args=[1]), {"company_name": "Ridgeline Roofing", "primary_color": "#1e40af", "estimate_valid_days": "30", "reminder_send_hour": "16", "reminder_message": REMINDER_DEFAULT, "_save": "Save"})
        self.assertEqual(r.status_code, 302)
        b = BrandSettings.objects.get()
        self.assertEqual((b.company_name, b.primary_color), ("Ridgeline Roofing", "#1e40af"))

    def test_admin_form_saves_estimate_contact_details(self):
        self.client.get(reverse("admin:core_brandsettings_changelist"))
        r = self.client.post(reverse("admin:core_brandsettings_change", args=[1]), {
            "company_name": "Ridgeline Roofing", "primary_color": "#1e40af", "company_phone": "501-555-0101", "company_email": "hi@ridge.test",
            "company_address": "1 Main", "license_number": "L-1", "estimate_valid_days": "45", "reminder_send_hour": "16", "reminder_message": REMINDER_DEFAULT, "estimate_terms": "Net 10.", "_save": "Save"})
        self.assertEqual(r.status_code, 302)
        b = BrandSettings.objects.get()
        self.assertEqual((b.company_phone, b.company_email, b.license_number, b.estimate_valid_days, b.estimate_terms), ("501-555-0101", "hi@ridge.test", "L-1", 45, "Net 10."))

    def test_admin_form_refuses_a_color_that_is_too_light(self):
        self.client.get(reverse("admin:core_brandsettings_changelist"))
        r = self.client.post(reverse("admin:core_brandsettings_change", args=[1]), {"company_name": "X", "primary_color": "#ffeb3b", "_save": "Save"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "too light for white button text")
        self.assertEqual(BrandSettings.objects.get().primary_color, "#7c3aed")

    def test_admin_form_uploads_then_clears_a_logo(self):
        self.client.get(reverse("admin:core_brandsettings_changelist"))
        url = reverse("admin:core_brandsettings_change", args=[1])
        base = {"company_name": "X", "primary_color": "#7c3aed", "estimate_valid_days": "30", "reminder_send_hour": "16", "reminder_message": REMINDER_DEFAULT, "_save": "Save"}
        self.assertEqual(self.client.post(url, {**base, "logo": self.png()}).status_code, 302)
        b = BrandSettings.objects.get()
        self.assertTrue(b.logo and b.logo.storage.exists(b.logo.name))
        old = b.logo.name
        self.assertEqual(self.client.post(url, {**base, "logo-clear": "on"}).status_code, 302)
        b = BrandSettings.objects.get()
        self.assertFalse(b.logo)
        self.assertFalse(b.icon.storage.exists(old), "the cleared file should be deleted")

    def test_replacing_a_logo_deletes_the_old_file(self):
        b = self.save_brand(logo=self.png("one.png"))
        first = b.logo.name
        b = self.save_brand(logo=self.png("two.png"))
        self.assertNotEqual(first, b.logo.name)
        self.assertFalse(b.logo.storage.exists(first))
        self.assertTrue(b.logo.storage.exists(b.logo.name))

    def test_upload_checks(self):
        for bad in [SimpleUploadedFile("evil.exe", b"MZ"), SimpleUploadedFile("notes.txt", b"hi"),
                    SimpleUploadedFile("big.png", b"0" * (branding.MAX_UPLOAD_BYTES + 1)),
                    SimpleUploadedFile("x.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'),
                    SimpleUploadedFile("y.svg", b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>')]:
            with self.assertRaises(ValidationError, msg=bad.name):
                branding.validate_logo(bad)
        branding.validate_logo(SimpleUploadedFile("ok.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="4" height="4"/></svg>'))
        branding.validate_logo(self.png())
        with self.assertRaises(ValidationError):
            branding.validate_favicon(SimpleUploadedFile("f.jpg", b"x"))
        branding.validate_favicon(SimpleUploadedFile("f.ico", b"x"))

    def test_sidebar_link_and_page_are_for_people_who_can_edit_branding(self):
        self.assertContains(self.client.get(reverse("admin:index")), reverse("admin:core_brandsettings_changelist"))
        clerk = get_user_model().objects.create_user("clerk", password="pw", is_staff=True)
        self.client.force_login(clerk)
        self.assertNotContains(self.client.get(reverse("admin:index")), reverse("admin:core_brandsettings_changelist"))
        self.assertEqual(self.client.get(reverse("admin:core_brandsettings_change", args=[1])).status_code, 403)
        self.assertEqual(self.client.post(reverse("admin:core_brandsettings_change", args=[1]), {"company_name": "Hacked", "primary_color": "#000000"}).status_code, 403)

    def test_custom_pages_use_the_brand_color_not_a_hardcoded_one(self):
        import pathlib
        folder = pathlib.Path(__file__).parent / "templates" / "core"
        for name in ("customer_page.html", "_tree_styles.html", "pipeline_board.html", "schedule_board.html", "_board_toast.html"):
            text = (folder / name).read_text()
            self.assertIn("var(--color-primary-", text, name)
            for line in text.splitlines():
                if "--accent:" in line or "--today-line:" in line:
                    self.assertIn("var(--color-primary-", line, f"{name}: {line.strip()[:60]}")

    def test_company_name_is_escaped(self):
        self.save_brand(company_name="<b>Hi</b> & Sons")
        page = self.client.get(reverse("admin:index"))
        self.assertNotContains(page, "<b>Hi</b>")


# ==========================================================================
# Dashboard
# ==========================================================================
from django.contrib.auth.models import Permission  # noqa: E402

from . import dashboard as dash  # noqa: E402
from .models import Note, JobStageHistory  # noqa: E402

TODAY = date(2026, 10, 15)


class DashboardBase(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)

    def invoice(self, job, cents, status="sent", due=None, paid=0):
        inv = Invoice.objects.create(job=job, status=status, due_date=due)
        InvoiceLine.objects.create(invoice=inv, description="Roof", quantity=1, unit_price_cents=cents)
        if paid:
            Payment.objects.create(invoice=inv, method="check", amount_cents=paid, received_at=TODAY)
        return inv

    def limited_user(self, *codenames):
        u = get_user_model().objects.create_user("limited", password="pw", is_staff=True)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=codenames))
        self.client.force_login(u)
        return u


class DashboardPeriodTests(DashboardBase):
    def test_month_compares_same_span_of_last_month(self):
        s, e, ps, pe, *_ = dash.period_bounds("month", TODAY)
        self.assertEqual((s, e, ps, pe), (date(2026, 10, 1), TODAY, date(2026, 9, 1), date(2026, 9, 15)))

    def test_month_clamps_short_previous_month(self):
        _s, _e, ps, pe, *_ = dash.period_bounds("month", date(2026, 3, 31))
        self.assertEqual((ps, pe), (date(2026, 2, 1), date(2026, 2, 28)))

    def test_january_looks_back_into_december(self):
        _s, _e, ps, pe, *_ = dash.period_bounds("month", date(2026, 1, 20))
        self.assertEqual((ps, pe), (date(2025, 12, 1), date(2025, 12, 20)))

    def test_last30_and_year(self):
        s, e, ps, pe, *_ = dash.period_bounds("last30", TODAY)
        self.assertEqual((s, e, ps, pe), (date(2026, 9, 16), TODAY, date(2026, 8, 17), date(2026, 9, 15)))
        self.assertEqual((e - s).days, (pe - ps).days)
        s, e, ps, pe, *_ = dash.period_bounds("year", date(2024, 2, 29))
        self.assertEqual((s, ps, pe), (date(2024, 1, 1), date(2023, 1, 1), date(2023, 2, 28)))

    def test_unknown_range_falls_back_to_month(self):
        self.assertEqual(dash.build_dashboard("bogus", today=TODAY).range_key, "month")


class DashboardNumbersTests(DashboardBase):
    def stat(self, d, key):
        return next(s for s in d.stats if s.key == key)

    def test_sold_and_collected_with_previous_period(self):
        a = self.job("contracted", name="A", contract_total_cents=1000000, sold_at=date(2026, 10, 3))
        self.job("contracted", name="B", contract_total_cents=500000, sold_at=date(2026, 10, 20))   # after 'today': not counted
        self.job("contracted", name="C", contract_total_cents=400000, sold_at=date(2026, 9, 10))     # previous period
        self.job("contracted", name="D", contract_total_cents=900000, sold_at=date(2026, 9, 20))     # prev month, but after 9/15
        inv = self.invoice(a, 1000000)
        Payment.objects.create(invoice=inv, method="check", amount_cents=300000, received_at=date(2026, 10, 5))
        Payment.objects.create(invoice=inv, method="check", amount_cents=-50000, received_at=date(2026, 10, 6))   # refund
        Payment.objects.create(invoice=inv, method="check", amount_cents=70000, received_at=date(2026, 9, 2))
        d = dash.build_dashboard("month", today=TODAY)
        sold, got = self.stat(d, "sold"), self.stat(d, "collected")
        self.assertEqual((sold.value, sold.prev, sold.sub), (1000000, 400000, "1 job"))
        self.assertEqual((got.value, got.prev), (250000, 70000))
        self.assertEqual((sold.change, sold.direction), (150, "up"))

    def test_change_is_none_when_nothing_before_and_down_is_negative(self):
        self.assertIsNone(dash.Stat("x", "X", 5, 0).change)
        s = dash.Stat("x", "X", 50, 100)
        self.assertEqual((s.change, s.direction), (-50, "down"))
        self.assertEqual(dash.Stat("x", "X", 7, 7).direction, "same")

    def test_completed_and_new_counts(self):
        self.job("complete", name="A", completed_at=date(2026, 10, 2))
        self.job("complete", name="B", completed_at=date(2026, 9, 2))
        d = dash.build_dashboard("month", today=timezone.localdate())
        self.assertEqual(self.stat(d, "new_jobs").value, 2)           # created just now, within this month
        self.assertEqual(self.stat(d, "new_customers").value, 2)

    def test_pipeline_numbers_ignore_closed_stages(self):
        self.job("estimate", name="A", contract_total_cents=500000)
        self.job("paid", name="B", contract_total_cents=900000)
        d = dash.build_dashboard("month", today=TODAY)
        self.assertEqual((d.pipeline["open_jobs"], d.pipeline["open_value_cents"]), (1, 500000))
        self.assertNotIn("Paid", [s["label"] for s in d.stages])
        self.assertEqual(next(s for s in d.stages if s["label"] == "Estimate")["count"], 1)

    def test_receivables_use_real_balances(self):
        j = self.job("invoiced", name="A")
        self.invoice(j, 100000, due=date(2026, 10, 1), paid=40000)         # owes 600.00, overdue
        self.invoice(j, 50000, due=date(2026, 11, 1))                       # owes 500.00, not due
        self.invoice(j, 80000, due=date(2026, 9, 1), paid=80000)            # fully paid: ignored
        self.invoice(j, 70000, status="draft")                              # draft: counted separately
        self.invoice(j, 60000, status="void")                               # void: ignored
        r = dash.build_dashboard("month", today=TODAY).receivables
        self.assertEqual((r["owed_cents"], r["owed_count"]), (60000 + 50000, 2))
        self.assertEqual((r["overdue_cents"], r["overdue_count"], r["draft_count"]), (60000, 1, 1))

    def test_history_has_six_months_oldest_first_and_scales_bars(self):
        j = self.job("contracted", name="A", contract_total_cents=800000, sold_at=date(2026, 10, 2))
        self.job("contracted", name="B", contract_total_cents=400000, sold_at=date(2026, 5, 2))   # outside window
        inv = self.invoice(j, 800000)
        Payment.objects.create(invoice=inv, method="check", amount_cents=200000, received_at=date(2026, 8, 10))
        h = dash.build_dashboard("month", today=TODAY).history
        self.assertEqual(len(h), 6)
        self.assertEqual(h[0]["label"], "May")
        self.assertEqual((h[-1]["sold_cents"], h[-1]["sold_pct"]), (800000, 100))
        self.assertEqual((h[3]["collected_cents"], h[3]["collected_pct"]), (200000, 25))
        self.assertEqual(h[0]["sold_cents"], 400000)

    def test_rep_and_type_breakdown(self):
        self.job("contracted", name="A", contract_total_cents=600000, sold_at=date(2026, 10, 2), sales_rep=self.rep, job_type="retail")
        self.job("contracted", name="B", contract_total_cents=300000, sold_at=date(2026, 10, 3), job_type="insurance")
        d = dash.build_dashboard("month", today=TODAY)
        self.assertEqual([(r["name"], r["value_cents"], r["pct"]) for r in d.reps], [("Sam Sales", 600000, 100), ("No rep", 300000, 50)])
        self.assertEqual([(t["key"], t["count"]) for t in d.types], [("retail", 1), ("insurance", 1)])


class DashboardScheduleTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.crew = Crew.objects.create(name="Crew A")
        self.j = self.job("scheduled", name="Hayes", address="1 Main")
        self.now = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)   # local, so "today" is today at any hour

    def visit(self, days=0, kind="install", hours=3, **kw):
        s = timezone.localtime(self.now).replace(hour=9) + timedelta(days=days)
        return ScheduleEntry.objects.create(job=self.j, kind=kind, starts_at=s, ends_at=s + timedelta(hours=hours), **kw)

    def sched(self):
        return dash.build_dashboard("month").schedule

    def test_today_list_skips_cancelled_and_done(self):
        keep = self.visit(0, assigned_crew=self.crew)
        self.visit(0, kind="cleanup", assigned_crew=self.crew, status="cancelled")
        self.visit(0, kind="tearoff", assigned_crew=self.crew, status="done")
        self.visit(1, kind="inspection", assigned_crew=self.crew)
        s = self.sched()
        self.assertEqual([v["id"] for v in s["today"]], [keep.pk])
        self.assertEqual((s["today_count"], s["week_count"]), (1, 2))
        self.assertEqual(s["today"][0]["customer"], "Hayes")

    def test_unassigned_count_matches_visit_list_rules(self):
        self.visit(1, assigned_crew=self.crew)
        self.visit(2, kind="tearoff")                                  # nobody: counts
        self.visit(3, kind="delivery")                                 # deliveries need nobody
        self.visit(30, kind="install")                                 # beyond two weeks
        self.visit(4, kind="cleanup", status="cancelled")              # cancelled
        s = self.sched()
        self.assertEqual(s["unassigned_count"], 1)
        listed = vl.build_visit_list(needs_assignment=True).total_visits
        self.assertEqual(listed - 1, s["unassigned_count"])            # the list also shows the one 30 days out

    def test_person_counts_as_assigned_and_is_not_double_counted(self):
        v = self.visit(2, kind="tearoff")
        v.employees.add(Employee.objects.create(name="A", role="laborer"), Employee.objects.create(name="B", role="laborer"))
        self.visit(3, kind="install")
        self.assertEqual(self.sched()["unassigned_count"], 1)

    def test_more_today_when_over_limit(self):
        for i in range(dash.TODAY_LIMIT + 2):
            self.visit(0, assigned_crew=self.crew)
        s = self.sched()
        self.assertEqual((len(s["today"]), s["more_today"], s["today_count"]), (dash.TODAY_LIMIT, 2, dash.TODAY_LIMIT + 2))


class DashboardActivityTests(DashboardBase):
    def test_mixed_newest_first_and_capped(self):
        j = self.job("lead", name="Kim")
        JobStageHistory.objects.create(job=j, from_stage=self.s["lead"], to_stage=self.s["estimate"])
        Note.objects.create(job=j, body="Left a voicemail")
        Communication.objects.create(contact=j.primary_contact, job=j, channel="call", direction="in", body="asked about hail", sent_at=timezone.now())
        a = dash.build_dashboard("month").activity
        kinds = [i["kind"] for i in a]
        self.assertEqual(sorted(kinds), ["Call", "Note", "Stage"])
        self.assertEqual(next(i for i in a if i["kind"] == "Stage")["text"], "Lead → Estimate")
        for _ in range(12):
            Note.objects.create(job=j, body="more")
        self.assertEqual(len(dash.build_dashboard("month").activity), dash.ACTIVITY_LIMIT)

    def test_new_job_history_without_from_stage(self):
        j = self.job("lead", name="Kim")
        JobStageHistory.objects.create(job=j, from_stage=None, to_stage=self.s["lead"])
        self.assertEqual(dash.build_dashboard("month").activity[0]["text"], "started in Lead")


class DashboardPageTests(DashboardBase):
    def test_landing_page_is_the_dashboard_and_greets_by_name(self):
        self.boss.first_name = "Sarah"
        self.boss.save()
        r = self.client.get("/admin/")
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, "core/dashboard.html")
        self.assertRegex(r.content.decode(), r"Good (morning|afternoon|evening), Sarah")
        self.assertEqual(reverse("admin:index"), "/admin/")

    def test_falls_back_to_username_and_old_index_moved(self):
        self.assertContains(self.client.get("/admin/"), ", boss")
        r = self.client.get("/admin/apps/")
        self.assertEqual(r.status_code, 200)
        self.assertTemplateNotUsed(r, "core/dashboard.html")

    def test_login_lands_on_dashboard(self):
        self.client.logout()
        r = self.client.post("/admin/login/?next=/admin/", {"username": "boss", "password": "pw"}, follow=True)
        self.assertTemplateUsed(r, "core/dashboard.html")

    def test_anonymous_is_sent_to_login(self):
        self.client.logout()
        r = self.client.get("/admin/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/admin/login/", r["Location"])

    def test_shows_numbers_in_dollars(self):
        self.job("estimate", name="A", contract_total_cents=1234500, sold_at=timezone.localdate())
        html = self.client.get("/admin/").content.decode()
        self.assertIn("$12,345", html)
        self.assertIn('data-stat="sold"', html)

    def test_range_switch_and_bad_range(self):
        self.assertContains(self.client.get("/admin/?range=year"), "so far")
        self.assertEqual(self.client.get("/admin/?range=<script>").status_code, 200)
        self.assertNotContains(self.client.get("/admin/?range=<script>"), "<script>alert")

    def test_names_are_escaped(self):
        j = self.job("lead", name="<b>Evil</b>")
        Note.objects.create(job=j, body="<script>alert(1)</script>")
        html = self.client.get("/admin/").content.decode()
        self.assertNotIn("<b>Evil</b>", html)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;b&gt;Evil&lt;/b&gt;", html)

    def test_company_name_comes_from_branding(self):
        BrandSettings(company_name="Pauli Roofing").save()
        self.assertContains(self.client.get("/admin/"), "Pauli Roofing")

    def test_empty_database_renders(self):
        r = self.client.get("/admin/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Nothing scheduled today")


class DashboardPermissionTests(DashboardBase):
    def setUp(self):
        super().setUp()
        j = self.job("estimate", name="Secret Customer", contract_total_cents=777700, sold_at=timezone.localdate())
        self.invoice(j, 123400)

    def test_schedule_only_user_sees_no_money_or_pipeline(self):
        self.limited_user("view_scheduleentry")
        html = self.client.get("/admin/").content.decode()
        self.assertIn('id="db-today"', html)
        for hidden in ("$7,777", "db-owed", "db-pipeline", "db-activity", "data-stat="):
            self.assertNotIn(hidden, html)

    def test_job_viewer_without_invoice_rights_sees_no_money(self):
        self.limited_user("view_job")
        html = self.client.get("/admin/").content.decode()
        self.assertIn('id="db-pipeline"', html)
        self.assertNotIn("db-owed", html)
        self.assertNotIn("db-history", html)
        self.assertNotIn('data-stat="collected"', html)
        self.assertIn('data-stat="sold"', html)

    def test_money_viewer_sees_collected_and_owed(self):
        self.limited_user("view_job", "view_invoice", "view_payment")
        html = self.client.get("/admin/").content.decode()
        self.assertIn("db-owed", html)
        self.assertIn('data-stat="collected"', html)
        self.assertIn("$1,234", html)

    def test_user_with_nothing_gets_friendly_welcome_not_numbers(self):
        self.limited_user()
        r = self.client.get("/admin/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("doesn&rsquo;t have any company numbers", html)
        self.assertNotIn("Secret Customer", html)
        self.assertNotIn("data-stat=", html)

    def test_hidden_groups_are_not_queried(self):
        d = dash.build_dashboard("month", schedule=False, pipeline=False, money=False, activity=False, today=TODAY)
        self.assertEqual((d.stats, d.schedule, d.receivables, d.pipeline, d.activity, d.history), ([], None, None, None, [], []))


class VisitListRainButtonTests(VisitListBase):
    """Rain out from the visit list (same endpoint and rules as the schedule board)."""

    def items(self, **kw):
        return {i.id: i for c in self.build(**kw).customers for j in c.jobs for i in j.visits}

    def post(self, name, payload):
        import json as _json
        return self.client.post(reverse(name), _json.dumps(payload), content_type="application/json").json()

    def test_only_weather_sensitive_live_visits_get_a_rain_day(self):
        inst = self.visit(self.hayes, "install", 1, crew=self.crew_a)
        deliv = self.visit(self.hayes, "delivery", 2)
        clean = self.visit(self.hayes, "walkthrough", 3, crew=self.crew_a)
        done = self.visit(self.lee, "tearoff", 4, crew=self.crew_a, status="done")
        rain = self.visit(self.lee, "install", 5, crew=self.crew_a, status="rained_out")
        got = self.items(status="all")
        self.assertTrue(got[inst.pk].rain_day)
        for e in (deliv, clean, done, rain):
            self.assertEqual(got[e.pk].rain_day, "", e.kind)

    def test_rain_day_is_start_day_for_future_and_today_for_a_multiday_visit_under_way(self):
        future = self.visit(self.hayes, "install", 3, crew=self.crew_a)
        got = self.items()[future.pk]
        self.assertEqual(got.rain_day, timezone.localtime(future.starts_at).date().isoformat())
        today = timezone.localtime().replace(hour=7, minute=0, second=0, microsecond=0)
        multi = ScheduleEntry.objects.create(job=self.lee, kind="install", starts_at=today - timedelta(days=1), ends_at=today + timedelta(days=2, hours=9), assigned_crew=self.crew_a, status="in_progress")
        self.assertEqual(self.items()[multi.pk].rain_day, timezone.localdate().isoformat())

    def test_button_renders_for_people_who_may_rain_out_only(self):
        from django.contrib.auth.models import Permission
        e = self.visit(self.hayes, "install", 1, crew=self.crew_a)
        r = self.client.get(reverse("visit_list"))
        self.assertContains(r, "data-rain-day=")
        self.assertContains(r, reverse("schedule_rain"))
        editor = get_user_model().objects.create_user("ed", "e@example.com", "pw", is_staff=True)
        editor.user_permissions.add(*Permission.objects.filter(codename__in=["view_scheduleentry", "change_scheduleentry"]))
        self.client.force_login(editor)                       # may change but not add: the rain endpoint refuses, so no button
        r = self.client.get(reverse("visit_list"))
        self.assertContains(r, 'data-status="confirmed"')
        self.assertNotContains(r, "data-rain-day=")

    def test_dry_run_then_rain_out_then_undo(self):
        e = self.visit(self.hayes, "install", 2, crew=self.crew_a)
        day = self.items()[e.pk].rain_day
        dry = self.post("schedule_rain", {"day": day, "entries": [e.pk], "dry_run": True})
        self.assertTrue(dry["ok"])
        self.assertEqual([v["split"] for v in dry["visits"]], [False])
        e.refresh_from_db()
        self.assertEqual(e.status, "planned")                 # a dry run changes nothing
        res = self.post("schedule_rain", {"day": day, "entries": [e.pk]})
        self.assertTrue(res["ok"])
        e.refresh_from_db()
        self.assertEqual(e.status, "rained_out")
        self.assertNotIn(e.pk, self.items())                  # drops off the default (active) list
        self.assertIn(e.pk, self.items(status="rained_out"))
        self.assertTrue(self.post("schedule_undo", res["undo"])["ok"])
        e.refresh_from_db()
        self.assertEqual(e.status, "planned")

    def test_multiday_visit_only_rains_out_the_chosen_day(self):
        s = self.n.replace(hour=7) + timedelta(days=2)
        e = ScheduleEntry.objects.create(job=self.hayes, kind="install", starts_at=s, ends_at=s + timedelta(days=2, hours=9), assigned_crew=self.crew_a)
        day = self.items()[e.pk].rain_day
        dry = self.post("schedule_rain", {"day": day, "entries": [e.pk], "dry_run": True})
        self.assertTrue(dry["visits"][0]["split"])            # the button says "only <day>"
        self.assertEqual(ScheduleEntry.objects.filter(job=self.hayes, status="rained_out").count(), 0)
        self.post("schedule_rain", {"day": day, "entries": [e.pk]})
        self.assertEqual(ScheduleEntry.objects.filter(job=self.hayes, status="rained_out").count(), 1)
        self.assertGreaterEqual(ScheduleEntry.objects.filter(job=self.hayes).exclude(status="rained_out").count(), 1)


# ==========================================================================
# Address suggestions (Google Places)
# ==========================================================================
from . import places  # noqa: E402


class PlacesWidgetTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.contact = Contact.objects.create(name="Pat")

    def pages(self):
        return [self.client.get(reverse("admin:core_property_add")), self.client.get(reverse("admin:core_contact_change", args=[self.contact.pk]))]

    @override_settings(GOOGLE_MAPS_API_KEY="KEY123", GOOGLE_PLACES_BIAS="")
    def test_address_box_gets_suggestions_when_a_key_is_set(self):
        for r in self.pages():
            html = r.content.decode()
            self.assertIn('data-places-key="KEY123"', html)
            self.assertIn("core/address_places.js", html)
            self.assertNotIn("data-places-bias", html)

    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_plain_text_box_without_a_key(self):
        for r in self.pages():
            self.assertNotIn("data-places-key", r.content.decode())

    @override_settings(GOOGLE_MAPS_API_KEY="K", GOOGLE_PLACES_BIAS="34.74,-92.29")
    def test_bias_is_passed_when_valid_and_ignored_when_junk(self):
        self.assertIn('data-places-bias="34.74,-92.29"', self.pages()[0].content.decode())
        with override_settings(GOOGLE_PLACES_BIAS="nonsense"):
            self.assertNotIn("data-places-bias", self.pages()[0].content.decode())
        self.assertEqual((places.parse_bias("1,2"), places.parse_bias("91,0"), places.parse_bias(""), places.parse_bias("a,b")), ((1.0, 2.0), None, None, None))

    @override_settings(GOOGLE_MAPS_API_KEY="KEY123")
    def test_only_the_address_field_is_a_places_box_and_saving_still_works(self):
        html = self.pages()[0].content.decode()
        self.assertEqual(html.count("data-places-key"), 1)
        with mock.patch("core.geocoding._fetch_json", return_value={}):
            r = self.client.post(reverse("admin:core_property_add"), {"contact": self.contact.pk, "address": "12 Oak St", "city": "Conway", "state": "AR", "zip_code": "72032", "latitude": "35.088100", "longitude": "-92.442100", "notes": ""})
        self.assertEqual(r.status_code, 302)
        p = Property.objects.get(address="12 Oak St")
        self.assertEqual((str(p.latitude), str(p.longitude)), ("35.088100", "-92.442100"))   # picked position is kept, not re-geocoded

    def test_inline_rows_added_later_use_the_same_widget(self):
        with override_settings(GOOGLE_MAPS_API_KEY="KEY123"):
            html = self.client.get(reverse("admin:core_contact_change", args=[self.contact.pk])).content.decode()
        self.assertIn("properties-__prefix__-address", html)
        self.assertGreaterEqual(html.count("data-places-key"), 1)


# ==========================================================================
# My day (crew page + time clock)
# ==========================================================================
from django.db import IntegrityError  # noqa: E402

from . import myday  # noqa: E402
from .models import EmployeePayRate, TimeEntry  # noqa: E402


class MyDayBase(PipelineTestBase):
    def setUp(self):
        super().setUp()
        User = get_user_model()
        self.lead = Employee.objects.create(name="Lee Lead", role="crew_lead")
        self.al = Employee.objects.create(name="Al Laborer", role="laborer")
        self.bo = Employee.objects.create(name="Bo Laborer", role="laborer")
        self.cy = Employee.objects.create(name="Cy Other", role="laborer")
        self.crew = Crew.objects.create(name="Crew A", lead=self.lead)
        self.crew.members.set([self.al, self.bo])
        self.other_crew = Crew.objects.create(name="Crew B")
        self.other_crew.members.set([self.cy])
        for e in (self.lead, self.al, self.bo, self.cy):
            EmployeePayRate.objects.create(employee=e, hourly_rate_cents=2500, effective_from=date(2020, 1, 1))
        self.al_user = User.objects.create_user("al", password="pw", is_staff=True)
        self.al.user = self.al_user
        self.al.save()
        self.job1 = self.job("scheduled", name="Hayes", address="12 Oak St")
        self.job2 = self.job("scheduled", name="Lee", address="9 Elm Ct")
        self.n = timezone.localtime().replace(hour=7, minute=0, second=0, microsecond=0)

    def visit(self, job=None, days=0, hours=8, kind="install", crew="crew", named=None, **kw):
        s = self.n + timedelta(days=days)
        e = ScheduleEntry.objects.create(job=job or self.job1, kind=kind, starts_at=s, ends_at=s + timedelta(hours=hours),
                                         assigned_crew=self.crew if crew == "crew" else crew, **kw)
        if named:
            e.employees.set(named)
        return e

    def post(self, name, payload, client=None):
        import json as _json
        return (client or self.client).post(reverse(name), _json.dumps(payload), content_type="application/json")


class MyDayVisitsTests(MyDayBase):
    def ids(self, emp, days=0):
        lo, hi = myday._day_bounds(timezone.localdate() + timedelta(days=days))
        return [e.pk for e, _ in myday.visits_for(emp, lo, hi)]

    def test_crew_members_and_lead_see_the_crews_visits_others_do_not(self):
        v = self.visit()
        for emp in (self.al, self.bo, self.lead):
            self.assertEqual(self.ids(emp), [v.pk])
        self.assertEqual(self.ids(self.cy), [])

    def test_people_named_on_a_visit_replace_the_crew(self):
        v = self.visit(named=[self.al])
        self.assertEqual(self.ids(self.al), [v.pk])
        self.assertEqual(self.ids(self.bo), [])               # crew member not named: not on it
        self.assertEqual(self.ids(self.lead), [])
        extra = self.visit(job=self.job2, crew=None, named=[self.cy])
        self.assertEqual(self.ids(self.cy), [extra.pk])         # works with no crew at all

    def test_today_upcoming_and_cancelled(self):
        today = self.visit()
        self.visit(job=self.job2, days=2, kind="tearoff")
        self.visit(days=9, kind="cleanup")                       # beyond the look-ahead
        gone = self.visit(days=0, kind="inspection", status="cancelled")
        d = myday.build_my_day(self.al)
        self.assertEqual([v["id"] for v in d.today_visits], [today.pk])
        self.assertEqual([[v["kind"] for v in u["visits"]] for u in d.upcoming], [["Tear-off"]])
        self.assertNotIn(gone.pk, [v["id"] for v in d.today_visits])

    def test_card_has_directions_phone_notes_and_teammates(self):
        self.job1.primary_contact.phone = "(501) 555-0142"
        self.job1.primary_contact.save()
        self.job1.site.notes = "Gate code 4411"
        self.job1.site.latitude, self.job1.site.longitude = "35.088100", "-92.442100"
        self.job1.site.save()
        self.visit(notes="Bring the long ladder")
        c = myday.build_my_day(self.al).today_visits[0]
        self.assertEqual((c["customer"], c["tel"], c["site_notes"], c["visit_notes"]), ("Hayes", "5015550142", "Gate code 4411", "Bring the long ladder"))
        self.assertIn("query=35.088100,-92.442100", c["maps_url"])
        self.assertEqual(c["team"], ["Bo Laborer", "Lee Lead"])      # not "Al" himself

    def test_maps_link_falls_back_to_the_address(self):
        self.visit()
        self.assertIn("12+Oak+St", myday.build_my_day(self.al).today_visits[0]["maps_url"])


class MyDayClockTests(MyDayBase):
    def test_clock_in_creates_an_entry_with_rate_snapshot(self):
        r = myday.clock_in(self.al, self.job1.pk)
        t = r["entry"]
        self.assertEqual((t.employee, t.job, t.source, t.clock_out, t.hourly_rate_cents), (self.al, self.job1, "clock", None, 2500))

    def test_cannot_clock_in_twice_or_on_a_missing_job(self):
        myday.clock_in(self.al, self.job1.pk)
        with self.assertRaisesMessage(myday.ClockError, "Clock out first"):
            myday.clock_in(self.al, self.job2.pk)
        for bad in (None, 999999, "5", True):
            with self.assertRaises(myday.ClockError):
                myday.clock_in(self.bo, bad)

    def test_database_refuses_two_open_entries(self):
        TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=timezone.now())
        from django.db import transaction
        with self.assertRaises(IntegrityError), transaction.atomic():
            TimeEntry.objects.create(employee=self.al, job=self.job2, clock_in=timezone.now())
        TimeEntry.objects.create(employee=self.bo, job=self.job1, clock_in=timezone.now())      # someone else is fine

    def test_clock_in_from_todays_visit_starts_it(self):
        v = self.visit()
        r = myday.clock_in(self.al, self.job1.pk, v.pk)
        v.refresh_from_db()
        self.assertEqual((v.status, r["started_visit"], r["entry"].schedule_entry), ("in_progress", True, v))

    def test_clock_in_from_a_future_visit_does_not_start_it(self):
        v = self.visit(days=2)
        myday.clock_in(self.al, self.job1.pk, v.pk)
        v.refresh_from_db()
        self.assertEqual(v.status, "planned")

    def test_visit_must_be_mine_and_match_the_job(self):
        mine = self.visit()
        theirs = self.visit(job=self.job2, crew=self.other_crew)
        with self.assertRaisesMessage(myday.ClockError, "isn't on your schedule"):
            myday.clock_in(self.al, self.job2.pk, theirs.pk)
        with self.assertRaisesMessage(myday.ClockError, "isn't on your schedule"):
            myday.clock_in(self.al, self.job2.pk, mine.pk)            # right visit, wrong job
        self.assertFalse(TimeEntry.objects.exists())

    def test_clock_out_computes_hours_and_cost(self):
        t0 = timezone.now() - timedelta(hours=8, minutes=30)
        myday.clock_in(self.al, self.job1.pk, now=t0)
        r = myday.clock_out(self.al, 30, now=t0 + timedelta(hours=8, minutes=30))
        self.assertEqual((float(r["entry"].hours), r["entry"].cost_cents, r["entry"].break_minutes), (8.0, 20000, 30))
        self.assertIn("8h 00m", r["summary"])

    def test_clock_out_validation(self):
        with self.assertRaisesMessage(myday.ClockError, "not clocked in"):
            myday.clock_out(self.al)
        myday.clock_in(self.al, self.job1.pk)
        for bad in (-1, 241, "30", 1.5, True):
            with self.assertRaises(myday.ClockError):
                myday.clock_out(self.al, bad)
        with self.assertRaisesMessage(myday.ClockError, "longer than"):
            myday.clock_out(self.al, 60)                               # clocked in seconds ago
        self.assertIsNone(myday.open_entry(self.al).clock_out)

    def test_undo_clock_in_and_out_within_the_window(self):
        t = myday.clock_in(self.al, self.job1.pk)["entry"]
        self.assertEqual(myday.undo_clock(self.al, "in", t.pk), "in")
        self.assertFalse(TimeEntry.objects.exists())
        t = myday.clock_in(self.al, self.job1.pk, now=timezone.now() - timedelta(hours=2))["entry"]
        myday.clock_out(self.al, 15)
        self.assertEqual(myday.undo_clock(self.al, "out", t.pk), "out")
        t.refresh_from_db()
        self.assertEqual((t.clock_out, t.break_minutes), (None, 0))
        self.assertIsNone(myday.undo_clock(self.al, "in", 424242))     # already gone: harmless

    def test_undo_windows_ownership_and_source(self):
        old = timezone.now() - timedelta(minutes=30)
        t = myday.clock_in(self.al, self.job1.pk, now=old)["entry"]
        with self.assertRaisesMessage(myday.ClockError, "can't be undone"):
            myday.undo_clock(self.al, "in", t.pk)
        self.assertIsNone(myday.undo_clock(self.bo, "in", t.pk))       # someone else's entry is invisible
        self.assertTrue(TimeEntry.objects.filter(pk=t.pk).exists())
        t.delete()
        manual = TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=timezone.now(), source="manual")
        with self.assertRaisesMessage(myday.ClockError, "time clock"):
            myday.undo_clock(self.al, "in", manual.pk)
        with self.assertRaises(myday.ClockError):
            myday.undo_clock(self.al, "sideways", manual.pk)

    def test_undo_clock_out_refused_when_clocked_in_elsewhere(self):
        t = myday.clock_in(self.al, self.job1.pk, now=timezone.now() - timedelta(hours=1))["entry"]
        myday.clock_out(self.al)
        myday.clock_in(self.al, self.job2.pk)
        with self.assertRaisesMessage(myday.ClockError, "somewhere else"):
            myday.undo_clock(self.al, "out", t.pk)


class MyDayHoursAndStatusTests(MyDayBase):
    def test_week_and_today_totals_include_a_running_clock(self):
        now = timezone.now()
        TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=now - timedelta(hours=10), clock_out=now - timedelta(hours=6), source="clock")
        TimeEntry.objects.create(employee=self.al, job=self.job2, clock_in=now - timedelta(hours=2), source="clock")
        TimeEntry.objects.create(employee=self.bo, job=self.job2, clock_in=now - timedelta(hours=9), clock_out=now - timedelta(hours=1), source="clock")   # not mine
        d = myday.build_my_day(self.al, now=now)
        if timezone.localtime(now - timedelta(hours=10)).date() == timezone.localdate(now):
            self.assertEqual(d.today_total, "6h 00m")
        self.assertTrue(d.clock["open"])
        self.assertEqual(len(d.week), 7)
        self.assertEqual(sum(1 for w in d.week if w["today"]), 1)

    def test_job_picker_lists_todays_jobs_first_and_skips_closed_jobs(self):
        self.visit(job=self.job2)
        done = self.job("paid", name="Closed", address="1 Done Way")
        groups = dict(myday.build_my_day(self.al).job_groups)
        self.assertEqual([j for j, _ in groups["On your schedule today"]], [self.job2.pk])
        self.assertIn(self.job1.pk, [j for j, _ in groups["Other open jobs"]])
        self.assertNotIn(done.pk, [j for g in groups.values() for j, _ in g])

    def test_start_and_finish_my_visit_but_nothing_else(self):
        v = self.visit()
        myday.set_visit_status(self.al, v.pk, "in_progress")
        myday.set_visit_status(self.al, v.pk, "done")
        v.refresh_from_db()
        self.assertEqual(v.status, "done")
        v2 = self.visit(job=self.job2)
        for bad in ("cancelled", "rained_out", "planned", "nonsense"):
            with self.assertRaises(myday.ClockError):
                myday.set_visit_status(self.al, v2.pk, bad)
        theirs = self.visit(job=self.job2, crew=self.other_crew)
        with self.assertRaisesMessage(myday.ClockError, "isn't on your schedule"):
            myday.set_visit_status(self.al, theirs.pk, "done")
        with self.assertRaises(myday.ClockError):
            myday.set_visit_status(self.al, 999999, "done")


class MyDayPageTests(MyDayBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.al_user)

    def test_crew_member_sees_their_day_and_the_sidebar_link(self):
        self.visit(notes="Bring the long ladder")
        r = self.client.get(reverse("myday"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Bring the long ladder")
        self.assertContains(r, 'data-clock="in"')
        self.assertContains(r, reverse("myday"))                      # sidebar entry

    def test_crew_login_lands_on_my_day_not_an_empty_dashboard(self):
        r = self.client.get("/admin/")
        self.assertRedirects(r, reverse("myday"))

    def test_login_not_linked_to_an_employee_gets_a_friendly_message(self):
        u = get_user_model().objects.create_user("nolink", password="pw", is_staff=True)
        self.client.force_login(u)
        r = self.client.get(reverse("myday"))
        self.assertContains(r, "isn&rsquo;t linked to an employee")
        self.assertNotContains(self.client.get(reverse("admin:index")), "My day</span>")
        r = self.post("myday_clock", {"action": "in", "job": self.job1.pk})
        self.assertEqual(r.status_code, 403)

    def test_inactive_employee_cannot_use_it(self):
        self.al.active = False
        self.al.save()
        self.assertEqual(self.post("myday_clock", {"action": "in", "job": self.job1.pk}).status_code, 403)

    def test_manager_can_look_at_someones_day_read_only(self):
        self.visit()
        self.client.force_login(self.boss)
        r = self.client.get(reverse("myday") + f"?as={self.al.pk}")
        self.assertContains(r, "Al Laborer&rsquo;s day")
        self.assertContains(r, "read-only")
        self.assertNotContains(r, 'data-clock="in"')
        self.assertNotContains(r, 'data-status=')

    def test_ordinary_crew_member_cannot_peek_at_a_coworker(self):
        self.visit(crew=self.other_crew, notes="SECRET-COWORKER-NOTE")
        r = self.client.get(reverse("myday") + f"?as={self.cy.pk}")
        self.assertNotContains(r, "SECRET-COWORKER-NOTE")
        self.assertNotContains(r, "Cy Other")

    def test_notes_are_escaped(self):
        self.visit(notes="<script>alert(1)</script>")
        self.assertNotContains(self.client.get(reverse("myday")), "<script>alert(1)</script>")

    def test_crew_login_cannot_open_the_rest_of_the_admin(self):
        self.assertEqual(self.client.get(reverse("admin:core_job_changelist")).status_code, 403)
        self.assertEqual(self.client.get(reverse("customer_directory")).status_code, 403)
        self.assertEqual(self.client.get(reverse("visit_list")).status_code, 403)

    def test_clock_endpoints_round_trip_with_undo(self):
        v = self.visit()
        r = self.post("myday_clock", {"action": "in", "job": self.job1.pk, "visit": v.pk}).json()
        self.assertTrue(r["ok"])
        self.assertIn("Visit started", r["summary"])
        self.assertTrue(TimeEntry.objects.filter(employee=self.al, clock_out__isnull=True).exists())
        self.assertFalse(self.post("myday_clock", {"action": "in", "job": self.job1.pk}).json()["ok"])     # already in
        self.assertTrue(self.post("myday_clock", r["undo"]).json()["ok"])
        self.assertFalse(TimeEntry.objects.exists())
        self.assertFalse(self.post("myday_clock", {"action": "bogus"}).json()["ok"])

    def test_clock_out_endpoint_and_visit_endpoint(self):
        v = self.visit()
        TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=timezone.now() - timedelta(hours=3), source="clock")
        out = self.post("myday_clock", {"action": "out", "break_minutes": 30}).json()
        self.assertTrue(out["ok"])
        self.assertEqual(TimeEntry.objects.get().break_minutes, 30)
        self.assertTrue(self.post("myday_visit", {"visit": v.pk, "status": "in_progress"}).json()["ok"])
        self.assertFalse(self.post("myday_visit", {"visit": v.pk, "status": "cancelled"}).json()["ok"])
        v.refresh_from_db()
        self.assertEqual(v.status, "in_progress")

    def test_endpoints_need_login_post_and_json(self):
        self.assertEqual(self.client.get(reverse("myday_clock")).status_code, 405)
        self.assertEqual(self.client.get(reverse("myday_visit")).status_code, 405)
        bad = self.client.post(reverse("myday_clock"), "not json", content_type="application/json")
        self.assertEqual(bad.status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.post(reverse("myday_clock"), "{}", content_type="application/json").status_code, 302)

    def test_a_visit_change_is_written_to_the_history(self):
        from django.contrib.admin.models import LogEntry
        v = self.visit()
        self.post("myday_visit", {"visit": v.pk, "status": "in_progress"})
        self.assertTrue(LogEntry.objects.filter(object_id=str(v.pk), change_message__contains="My day").exists())


class MyDayDashboardTests(MyDayBase):
    def test_manager_dashboard_shows_who_is_clocked_in(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get("/admin/"), "Nobody is clocked in right now")
        myday.clock_in(self.al, self.job1.pk)
        r = self.client.get("/admin/")
        self.assertContains(r, "Al Laborer")
        self.assertContains(r, 'id="db-clocked"')

    def test_clocked_in_card_hidden_without_time_entry_permission(self):
        from django.contrib.auth.models import Permission
        u = get_user_model().objects.create_user("sched", password="pw", is_staff=True)
        u.user_permissions.add(Permission.objects.get(codename="view_scheduleentry"))
        self.client.force_login(u)
        self.assertNotContains(self.client.get("/admin/"), 'id="db-clocked"')


class BoardPagePermissionTests(PipelineTestBase):
    def test_boards_open_for_people_with_view_rights_only(self):
        from django.contrib.auth.models import Permission
        u = get_user_model().objects.create_user("v", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual((self.client.get(reverse("schedule_board")).status_code, self.client.get(reverse("pipeline_board")).status_code), (403, 403))
        u.user_permissions.add(Permission.objects.get(codename="view_scheduleentry"))
        u = get_user_model().objects.get(pk=u.pk)
        self.client.force_login(u)
        self.assertEqual((self.client.get(reverse("schedule_board")).status_code, self.client.get(reverse("pipeline_board")).status_code), (200, 403))
        u.user_permissions.add(Permission.objects.get(codename="view_job"))
        u = get_user_model().objects.get(pk=u.pk)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("pipeline_board")).status_code, 200)


class CrewDaysTests(MyDayBase):
    def test_overview_counts_visits_clock_status_and_orders_working_people_first(self):
        self.visit(kind="tearoff")                                   # Crew A: lead, Al, Bo
        self.visit(job=self.job2, kind="install", crew=None, named=[self.cy])
        myday.clock_in(self.bo, self.job1.pk)
        rows = {r["name"]: r for r in myday.crew_overview()}
        self.assertEqual([rows[n]["visit_count"] for n in ("Al Laborer", "Bo Laborer", "Lee Lead", "Cy Other")], [1, 1, 1, 1])
        self.assertTrue(rows["Bo Laborer"]["clocked_in"])
        self.assertFalse(rows["Al Laborer"]["clocked_in"])
        self.assertIn("Tear-off", rows["Al Laborer"]["next"])
        self.assertTrue(rows["Al Laborer"]["linked"] and not rows["Bo Laborer"]["linked"])
        self.assertEqual(rows["Cy Other"]["next"].split(" - ")[-1], "Lee")        # the customer on that job

    def test_people_with_nothing_today_sort_last_and_cancelled_visits_do_not_count(self):
        self.visit(status="cancelled")
        self.visit(job=self.job2, crew=None, named=[self.cy])
        names = [r["name"] for r in myday.crew_overview()]
        self.assertEqual(names[0], "Cy Other")
        self.assertEqual({r["name"]: r["visit_count"] for r in myday.crew_overview()}["Al Laborer"], 0)

    def test_inactive_employees_are_left_out(self):
        self.cy.active = False
        self.cy.save()
        self.assertNotIn("Cy Other", [r["name"] for r in myday.crew_overview()])

    def test_page_and_sidebar_link_for_managers_only(self):
        self.visit()
        self.client.force_login(self.boss)
        r = self.client.get(reverse("crew_days"))
        self.assertContains(r, "Crew days")
        self.assertContains(r, f"?as={self.al.pk}")
        self.assertContains(self.client.get(reverse("admin:index")), reverse("crew_days"))     # sidebar button
        self.client.force_login(self.al_user)                                                   # a crew member
        self.assertEqual(self.client.get(reverse("crew_days")).status_code, 403)
        self.assertNotContains(self.client.get(reverse("myday")), 'href="' + reverse("crew_days") + '"')

    def test_clicking_a_person_opens_their_day_read_only(self):
        self.client.force_login(self.boss)
        r = self.client.get(f"{reverse('myday')}?as={self.bo.pk}")
        self.assertContains(r, "Bo Laborer&rsquo;s day")
        self.assertContains(r, reverse("crew_days"))              # way back to the list

    def test_names_are_escaped(self):
        self.cy.name = "<i>Cy</i>"
        self.cy.save()
        self.client.force_login(self.boss)
        html = self.client.get(reverse("crew_days")).content.decode()
        self.assertNotIn("<i>Cy</i>", html)
        self.assertIn("&lt;i&gt;Cy&lt;/i&gt;", html)


# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------
class RoleTests(TestCase):
    def login_as(self, role, name=None, **emp):
        User = get_user_model()
        name = name or f"u_{role}"
        u = User.objects.create_user(name, password="pw")
        e = Employee.objects.create(name=name, role=role, user=u, **emp)
        self.client.force_login(u)
        return u, e

    def code(self, url):
        return self.client.get(url).status_code

    def test_every_role_has_a_group_after_migrate(self):
        from django.contrib.auth.models import Group
        from . import roles
        for r in roles.ROLE_TABLE:
            self.assertTrue(Group.objects.filter(name=roles.group_name(r)).exists(), r)

    def test_table_names_only_real_permissions(self):
        from . import roles
        for r in roles.ROLE_TABLE:
            found, pairs = roles._perm_objects(r)
            self.assertEqual(len(found), len(pairs), r)

    def test_linking_login_sets_group_and_staff(self):
        u, _ = self.login_as("dispatcher")
        u.refresh_from_db()
        self.assertTrue(u.is_staff)
        self.assertEqual([g.name for g in u.groups.all()], ["Role - Dispatcher"])

    def test_role_change_swaps_group_and_keeps_other_groups(self):
        from django.contrib.auth.models import Group
        u, e = self.login_as("dispatcher")
        other = Group.objects.create(name="Custom")
        u.groups.add(other)
        e.role = "sales"
        e.save()
        self.assertEqual(sorted(g.name for g in u.groups.all()), ["Custom", "Role - Sales"])

    def test_unlinking_login_removes_role_group(self):
        u, e = self.login_as("office")
        e.user = None
        e.save()
        self.assertFalse(u.groups.exists())

    def test_switching_to_another_login_cleans_old_one(self):
        u, e = self.login_as("office")
        v = get_user_model().objects.create_user("v", password="pw")
        e.user = v
        e.save()
        self.assertFalse(u.groups.exists())
        self.assertEqual(v.groups.count(), 1)

    def test_inactive_employee_loses_role_group(self):
        u, e = self.login_as("office")
        e.active = False
        e.save()
        self.assertFalse(u.groups.exists())
        e.active = True
        e.save()
        self.assertEqual(u.groups.count(), 1)

    def test_crew_roles_have_no_admin_permissions(self):
        for r in ("crew_lead", "laborer"):
            u, _ = self.login_as(r)
            self.assertFalse(any(p.startswith("core.") for p in u.get_all_permissions()), r)
            self.assertEqual(self.code(reverse("admin:core_job_changelist")), 403, r)
            self.assertEqual(self.code(reverse("myday")), 200, r)

    def test_dispatcher_runs_schedule_but_not_money(self):
        self.login_as("dispatcher")
        self.assertEqual(self.code(reverse("schedule_board")), 200)
        self.assertEqual(self.code(reverse("admin:core_invoice_changelist")), 403)
        self.assertEqual(self.code(reverse("admin:core_estimate_changelist")), 403)
        self.assertEqual(self.code(reverse("admin:auth_user_changelist")), 403)

    def test_sales_works_estimates_but_not_invoices_or_time(self):
        self.login_as("sales")
        self.assertEqual(self.code(reverse("admin:core_estimate_changelist")), 200)
        self.assertEqual(self.code(reverse("admin:core_job_changelist")), 200)
        u = get_user_model().objects.get(username="u_sales")
        self.assertFalse(u.has_perm("core.add_payment"))
        self.assertFalse(u.has_perm("core.change_invoice"))
        self.assertEqual(self.code(reverse("admin:core_timeentry_changelist")), 403)

    def test_office_handles_money_not_pay_rates_or_branding(self):
        u, _ = self.login_as("office")
        self.assertEqual(self.code(reverse("admin:core_invoice_changelist")), 200)
        self.assertFalse(u.has_perm("core.view_employeepayrate"))
        self.assertFalse(u.has_perm("core.change_brandsettings"))
        self.assertFalse(u.has_perm("auth.view_user"))

    def test_pm_edits_jobs_but_cannot_delete_them(self):
        u, _ = self.login_as("pm")
        self.assertTrue(u.has_perm("core.change_job"))
        self.assertFalse(u.has_perm("core.delete_job"))
        self.assertFalse(u.has_perm("core.change_invoice"))

    def test_office_can_delete_work_records_but_not_money(self):
        u, _ = self.login_as("office")
        for p in ("core.delete_job", "core.delete_contact", "core.delete_estimate", "core.delete_scheduleentry", "core.delete_materialorder"):
            self.assertTrue(u.has_perm(p), p)
        for p in ("core.delete_invoice", "core.delete_payment", "core.delete_contract", "core.delete_brandsettings", "core.delete_employee", "auth.delete_user"):
            self.assertFalse(u.has_perm(p), p)

    def test_office_sees_profit_and_pm_cannot_delete(self):
        from . import roles
        u, _ = self.login_as("office")
        self.assertTrue(roles.may_profit(u))
        p, _ = self.login_as("pm")
        self.assertFalse(p.has_perm("core.delete_job"))

    def add_employee(self, **extra):
        data = {"name": "Sam Lee", "role": "laborer", "phone": "", "email": "sam@example.com", "active": "on", "hcp_id": "",
                "pay_rates-TOTAL_FORMS": "0", "pay_rates-INITIAL_FORMS": "0", "pay_rates-MIN_NUM_FORMS": "0", "pay_rates-MAX_NUM_FORMS": "1000"}
        data.update(extra)
        return self.client.post(reverse("admin:core_employee_add"), data, follow=True)

    def test_creating_an_employee_can_create_the_login_in_one_step(self):
        self.login_as("owner")
        r = self.add_employee(create_login="on")
        self.assertContains(r, "Login created for Sam Lee")
        self.assertContains(r, "Username: sam.")
        emp = Employee.objects.get(name="Sam Lee")
        self.assertEqual(emp.user.username, "sam")
        self.assertTrue(emp.user.is_staff)
        self.assertEqual([g.name for g in emp.user.groups.all()], ["Role - Laborer"])
        self.assertFalse(emp.user.has_usable_password() is False)
        from .middleware import must_change
        self.assertTrue(must_change(emp.user))          # a new login is asked to choose its own password

    def test_typed_password_is_used_and_not_echoed(self):
        self.login_as("owner")
        r = self.add_employee(create_login="on", login_username="sammy", login_password="Roof-Top-4471!")
        self.assertNotContains(r, "Roof-Top-4471")
        user = Employee.objects.get(name="Sam Lee").user
        self.assertEqual(user.username, "sammy")
        self.assertTrue(user.check_password("Roof-Top-4471!"))
        from .middleware import must_change
        self.assertTrue(must_change(user))

    def test_taken_username_is_refused_and_nothing_is_created(self):
        self.login_as("owner")
        r = self.add_employee(create_login="on", login_username="u_owner")
        self.assertContains(r, "already taken")
        self.assertFalse(Employee.objects.filter(name="Sam Lee").exists())

    def test_login_box_appears_once(self):
        self.login_as("owner")
        r = self.client.get(reverse("admin:core_employee_add"))
        self.assertContains(r, "This person signs in to the app", count=1)
        self.assertContains(r, "Temporary password", count=1)

    def test_unticked_creates_no_login(self):
        self.login_as("owner")
        self.add_employee()
        self.assertIsNone(Employee.objects.get(name="Sam Lee").user)

    def test_office_can_add_a_person_with_a_login(self):
        self.login_as("office")
        self.assertEqual(self.client.get(reverse("admin:core_employee_add")).status_code, 200)
        r = self.add_employee(create_login="on")
        self.assertContains(r, "Login created for Sam Lee")
        emp = Employee.objects.get(name="Sam Lee")
        self.assertEqual([g.name for g in emp.user.groups.all()], ["Role - Laborer"])
        from .middleware import must_change
        self.assertTrue(must_change(emp.user))

    def test_office_cannot_hand_out_the_owner_role(self):
        self.login_as("office")
        r = self.add_employee(create_login="on", role="owner")
        self.assertFalse(Employee.objects.filter(name="Sam Lee").exists())
        self.assertNotContains(self.client.get(reverse("admin:core_employee_add")), '<option value="owner">')

    def test_office_cannot_edit_an_owner_or_link_existing_logins(self):
        boss = Employee.objects.create(name="Big Boss", role="owner")
        self.login_as("office")
        r = self.client.post(reverse("admin:core_employee_change", args=[boss.pk]), {"name": "Hacked", "role": "laborer"})
        boss.refresh_from_db()
        self.assertEqual((boss.name, boss.role), ("Big Boss", "owner"))
        other = Employee.objects.create(name="Other", role="laborer")
        page = self.client.get(reverse("admin:core_employee_change", args=[other.pk]))
        self.assertNotContains(page, 'name="user"')

    def test_office_cannot_see_pay_or_delete_people(self):
        u, _ = self.login_as("office")
        self.assertFalse(u.has_perm("core.delete_employee"))
        Employee.objects.create(name="Paid Person", role="laborer")
        self.assertNotContains(self.client.get(reverse("admin:core_employee_changelist")), "Current $/hr")

    def test_dispatcher_cannot_add_people(self):
        self.login_as("dispatcher")
        self.assertEqual(self.client.get(reverse("admin:core_employee_add")).status_code, 403)

    def test_owner_has_everything_including_users(self):
        u, _ = self.login_as("owner")
        for p in ("core.delete_job", "core.change_brandsettings", "auth.add_user", "auth.change_group", "core.view_employeepayrate"):
            self.assertTrue(u.has_perm(p), p)
        self.assertEqual(self.code(reverse("admin:auth_group_changelist")), 200)

    def test_ensure_groups_keeps_hand_edits_and_reset_restores(self):
        from django.contrib.auth.models import Group, Permission
        from . import roles
        g = Group.objects.get(name=roles.group_name("dispatcher"))
        g.permissions.add(Permission.objects.get(codename="view_invoice"))
        roles.ensure_groups()
        self.assertTrue(g.permissions.filter(codename="view_invoice").exists())
        self.assertEqual(set(roles.ensure_groups().values()), {"kept"})
        roles.ensure_groups(reset=True)
        self.assertFalse(g.permissions.filter(codename="view_invoice").exists())
        self.assertEqual(g.permissions.count(), len(roles.codenames("dispatcher")))

    def test_sidebar_hides_what_a_role_cannot_open(self):
        u, _ = self.login_as("dispatcher")
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn(reverse("schedule_board"), html)
        self.assertNotIn(reverse("admin:core_invoice_changelist"), html)
        self.assertNotIn(reverse("admin:auth_group_changelist"), html)
        self.assertNotIn("Branding", html)

    def test_sidebar_for_crew_shows_my_day_only(self):
        self.login_as("laborer")
        html = self.client.get(reverse("myday")).content.decode()
        self.assertNotIn(reverse("pipeline_board"), html)
        self.assertNotIn(reverse("admin:core_job_changelist"), html)

    def test_setup_roles_command(self):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("setup_roles", stdout=out)
        self.assertIn("kept", out.getvalue())
        call_command("setup_roles", "--reset", stdout=out)
        self.assertIn("reset", out.getvalue())


# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------
import shutil as _shutil
import sqlite3 as _sqlite3
import tempfile as _tempfile
import zipfile as _zipfile
from pathlib import Path as _Path

from django.test import TransactionTestCase, override_settings

from . import backup as bk


class BackupPlanTests(TestCase):
    NOW = datetime(2026, 10, 8, 12, 0)

    def plan(self, days_ago_list):
        items = [(f"crm-backup-{(self.NOW - timedelta(days=d)):%Y%m%d-%H%M%S}.zip", self.NOW - timedelta(days=d)) for d in days_ago_list]
        return bk.plan_prune(items, self.NOW), items

    def test_everything_recent_is_kept(self):
        doomed, _ = self.plan(range(0, 14))
        self.assertEqual(doomed, set())

    def test_weekly_thinning_keeps_newest_per_week(self):
        # Sep 18 (a Friday) back to Sep 12: ISO weeks Sep 14-20 and Sep 7-13
        doomed, items = self.plan(range(20, 27))
        kept = sorted(when for n, when in items if n not in doomed)
        self.assertEqual([(w.month, w.day) for w in kept], [(9, 13), (9, 18)])

    def test_monthly_thinning_and_expiry(self):
        # 100, 101, 102 days ago are all in late June; 400 days is past a year
        doomed, items = self.plan([100, 101, 102, 400])
        kept = [when for n, when in items if n not in doomed]
        self.assertEqual(kept, [self.NOW - timedelta(days=100)])

    def test_newest_is_never_deleted_even_if_ancient(self):
        doomed, items = self.plan([500, 600])
        self.assertNotIn(items[0][0], doomed)
        self.assertIn(items[1][0], doomed)

    def test_valid_name_blocks_tricks(self):
        self.assertTrue(bk.valid_name("crm-backup-20261008-120000.zip"))
        for bad in ("../x.zip", "crm-backup-20261008-120000.zip/../../x", "db.sqlite3", "", None, "crm-backup-1.zip", "a/crm-backup-20261008-120000.zip"):
            self.assertFalse(bk.valid_name(bad), bad)


class BackupTests(TransactionTestCase):
    def setUp(self):
        self.tmp = _Path(_tempfile.mkdtemp())
        self.media = self.tmp / "media"
        self.media.mkdir()
        self.ov = override_settings(BACKUP_DIR=self.tmp / "b", BACKUP_EXTRA_DIR="", MEDIA_ROOT=self.media)
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        _shutil.rmtree(self.tmp, ignore_errors=True)

    def db_rows(self, zip_path, table="core_contact"):
        with _tempfile.TemporaryDirectory() as t:
            with _zipfile.ZipFile(zip_path) as z:
                z.extract("db.sqlite3", t)
            c = _sqlite3.connect(str(_Path(t) / "db.sqlite3"))
            try:
                return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            finally:
                c.close()

    @unittest.skipUnless(_conn.vendor == "sqlite", "checks the SQLite file format")
    def test_backup_contains_current_data_and_info(self):
        Contact.objects.create(name="Pat")
        r = bk.make_backup()
        self.assertEqual(self.db_rows(r.path), 1)
        self.assertIn("info.txt", _zipfile.ZipFile(r.path).namelist())
        self.assertGreater(r.rows, 0)
        self.assertTrue(r.path.name.startswith("crm-backup-"))

    def test_media_only_when_asked(self):
        (self.media / "a.txt").write_text("hi")
        plain = bk.make_backup(now=datetime(2026, 1, 1, 1, 0, 0))
        withm = bk.make_backup(include_media=True, now=datetime(2026, 1, 1, 1, 0, 5))
        self.assertNotIn("media/a.txt", _zipfile.ZipFile(plain.path).namelist())
        self.assertIn("media/a.txt", _zipfile.ZipFile(withm.path).namelist())

    def test_second_copy_and_its_failure_is_only_a_warning(self):
        extra = self.tmp / "usb"
        with override_settings(BACKUP_EXTRA_DIR=str(extra)):
            r = bk.make_backup()
            self.assertTrue((extra / r.path.name).exists())
        blocker = self.tmp / "afile"
        blocker.write_text("x")
        with override_settings(BACKUP_EXTRA_DIR=str(blocker / "sub")):
            r = bk.make_backup(now=datetime(2026, 1, 1, 1, 0, 0))
            self.assertTrue(r.path.exists())
            self.assertEqual(len(r.warnings), 1)

    def test_no_part_files_left_behind(self):
        bk.make_backup()
        self.assertEqual([f.name for f in (self.tmp / "b").iterdir() if f.name.endswith(".part")], [])

    @unittest.skipUnless(_conn.vendor == "sqlite", "checks the SQLite file format")
    def test_restore_brings_back_old_data_and_saves_a_safety_copy(self):
        Contact.objects.create(name="Keep")
        r = bk.make_backup(now=datetime(2026, 1, 1, 1, 0, 0))
        Contact.objects.create(name="Added later")
        self.assertEqual(Contact.objects.count(), 2)
        safety = bk.restore_backup(r.path, now=datetime(2026, 1, 1, 2, 0, 0))
        self.assertEqual(list(Contact.objects.values_list("name", flat=True)), ["Keep"])
        self.assertTrue(safety.path.name.startswith("before-restore-"))
        self.assertEqual(self.db_rows(safety.path), 2)       # nothing is lost by restoring

    @unittest.skipUnless(_conn.vendor == "sqlite", "checks the SQLite file format")
    def test_restore_refuses_garbage_and_changes_nothing(self):
        Contact.objects.create(name="Keep")
        junk = self.tmp / "junk.zip"
        junk.write_text("not a zip")
        with self.assertRaises(bk.BackupError):
            bk.restore_backup(junk)
        empty = self.tmp / "nodb.zip"
        with _zipfile.ZipFile(empty, "w") as z:
            z.writestr("hello.txt", "x")
        with self.assertRaises(bk.BackupError):
            bk.restore_backup(empty)
        bad = self.tmp / "baddb.zip"
        with _zipfile.ZipFile(bad, "w") as z:
            z.writestr("db.sqlite3", "this is not sqlite at all" * 50)
        with self.assertRaises(bk.BackupError):
            bk.restore_backup(bad)
        self.assertEqual(Contact.objects.count(), 1)

    def test_prune_removes_old_and_keeps_three_safety_copies(self):
        now = datetime(2026, 10, 8, 12, 0, 0)
        d = bk.backup_dir()
        for days in (0, 1, 500):
            t = now - timedelta(days=days)
            (d / f"crm-backup-{t:%Y%m%d-%H%M%S}.zip").write_bytes(b"x")
        for i in range(5):
            (d / f"before-restore-20261008-12000{i}.zip").write_bytes(b"x")
        gone = bk.prune_old(now)
        left = {b["name"] for b in bk.list_backups()}
        self.assertEqual(len([n for n in left if n.startswith("before-restore")]), 3)
        self.assertNotIn(f"crm-backup-{now - timedelta(days=500):%Y%m%d-%H%M%S}.zip", left)
        self.assertEqual(len([n for n in left if n.startswith("crm-backup")]), 2)
        self.assertEqual(len(gone), 3)

    def test_status_none_ok_stale(self):
        now = datetime(2026, 10, 8, 12, 0, 0)
        self.assertEqual(bk.status(now)[0], "none")
        bk.make_backup(now=now - timedelta(hours=2))
        self.assertEqual(bk.status(now)[0], "ok")
        self.assertEqual(bk.status(now + timedelta(hours=40))[0], "stale")

    def test_command_runs(self):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("backup_db", stdout=out)
        self.assertIn("Backup saved", out.getvalue())


class BackupPageTests(TestCase):
    def setUp(self):
        self.tmp = _Path(_tempfile.mkdtemp())
        self.ov = override_settings(BACKUP_DIR=self.tmp / "b", BACKUP_EXTRA_DIR="", MEDIA_ROOT=self.tmp / "m")
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        _shutil.rmtree(self.tmp, ignore_errors=True)

    def as_role(self, role):
        u = get_user_model().objects.create_user(f"x_{role}", password="pw")
        Employee.objects.create(name=role, role=role, user=u)
        self.client.force_login(u)

    def test_only_owner_may_open_post_or_download(self):
        r = bk.make_backup()
        for role in ("office", "dispatcher", "pm", "sales", "laborer"):
            self.as_role(role)
            self.assertEqual(self.client.get(reverse("backups")).status_code, 403, role)
            self.assertEqual(self.client.post(reverse("backups")).status_code, 403, role)
            self.assertEqual(self.client.get(reverse("backup_download", args=[r.path.name])).status_code, 403, role)
            self.client.logout()
        self.as_role("owner")
        self.assertEqual(self.client.get(reverse("backups")).status_code, 200)

    def test_back_up_now_button_makes_a_backup(self):
        self.as_role("owner")
        resp = self.client.post(reverse("backups"), follow=True)
        self.assertEqual(len(bk.list_backups()), 1)
        self.assertIn("Backup saved", resp.content.decode())
        self.assertIn(bk.list_backups()[0]["name"], resp.content.decode())

    def test_download_serves_only_our_files(self):
        self.as_role("owner")
        r = bk.make_backup()
        ok = self.client.get(reverse("backup_download", args=[r.path.name]))
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(b"".join(ok.streaming_content)[:2], b"PK")
        (self.tmp / "secret.zip").write_bytes(b"x")
        for bad in ("secret.zip", "..%2Fsecret.zip", "crm-backup-20200101-000000.zip"):
            self.assertEqual(self.client.get(f"/admin/backups/download/{bad}/").status_code, 404, bad)

    def test_dashboard_nudges_owner_only(self):
        self.as_role("owner")
        self.assertIn("no backups of your data", self.client.get(reverse("dashboard")).content.decode())
        bk.make_backup()
        self.assertNotIn("db-backup-warning", self.client.get(reverse("dashboard")).content.decode())
        self.client.logout()
        self.as_role("office")
        self.assertNotIn("db-backup-warning", self.client.get(reverse("dashboard")).content.decode())

    def test_sidebar_shows_backups_to_owner_only(self):
        self.as_role("owner")
        self.assertIn(reverse("backups"), self.client.get(reverse("dashboard")).content.decode())
        self.client.logout()
        self.as_role("office")
        self.assertNotIn(reverse("backups"), self.client.get(reverse("dashboard")).content.decode())


# ---------------------------------------------------------------------------
# Moving to PostgreSQL: the portable backup, private media, automatic backups
# ---------------------------------------------------------------------------
class PortableBackupTests(TransactionTestCase):
    def setUp(self):
        self.base = _Path(_tempfile.mkdtemp())
        self.tmp = self.base / "w"
        self.tmp.mkdir()
        self.ov = override_settings(BACKUP_DIR=self.tmp / "b", BACKUP_EXTRA_DIR="", MEDIA_ROOT=self.tmp / "m")
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        _shutil.rmtree(self.base, ignore_errors=True)

    def test_portable_zip_holds_json_not_a_db_file(self):
        Contact.objects.create(name="Pat")
        r = bk.make_backup(portable=True)
        names = _zipfile.ZipFile(r.path).namelist()
        self.assertIn("data.json", names)
        self.assertNotIn("db.sqlite3", names)

    def test_portable_round_trip_keeps_data_logins_and_roles(self):
        u = get_user_model().objects.create_user("lee", password="pw")
        Employee.objects.create(name="Lee", role="dispatcher", user=u)
        c = Contact.objects.create(name="Pat Customer")
        r = bk.make_backup(portable=True, now=datetime(2026, 1, 1, 1, 0, 0))
        Contact.objects.create(name="Added later")
        Employee.objects.all().delete()
        bk.restore_backup(r.path, now=datetime(2026, 1, 1, 2, 0, 0))
        self.assertEqual(list(Contact.objects.values_list("name", flat=True)), ["Pat Customer"])
        e = Employee.objects.get(name="Lee")
        self.assertEqual(e.user.username, "lee")
        self.assertEqual([g.name for g in e.user.groups.all()], ["Role - Dispatcher"])
        self.assertTrue(e.user.check_password("pw"))
        self.assertEqual(Contact.objects.create(name="Next").pk, c.pk + 1)      # ids carry on, no clashes

    def test_failed_load_changes_nothing(self):
        Contact.objects.create(name="Keep")
        bad = self.tmp / "bad.zip"
        with _zipfile.ZipFile(bad, "w") as z:
            z.writestr("data.json", '[{"model": "core.contact", "pk": 1, "fields": {"nonsense": 1}}]')
        with self.assertRaises(bk.BackupError):
            bk.restore_backup(bad)
        self.assertEqual(list(Contact.objects.values_list("name", flat=True)), ["Keep"])

    def test_unreadable_json_is_refused(self):
        junk = self.tmp / "junk.zip"
        with _zipfile.ZipFile(junk, "w") as z:
            z.writestr("data.json", "not json")
        with self.assertRaises(bk.BackupError):
            bk.restore_backup(junk)

    def test_media_comes_back_and_cannot_escape_the_folder(self):
        (self.tmp / "m").mkdir()
        (self.tmp / "m" / "a.txt").write_text("hi")
        Contact.objects.create(name="Pat")
        z = bk.make_backup(include_media=True, portable=True, now=datetime(2026, 1, 1, 1, 0, 0)).path
        (self.tmp / "m" / "a.txt").unlink()
        with _zipfile.ZipFile(z, "a") as zz:
            zz.writestr("media/../../evil.txt", "x")
        bk.restore_backup(z, now=datetime(2026, 1, 1, 2, 0, 0))
        self.assertEqual((self.tmp / "m" / "a.txt").read_text(), "hi")
        self.assertFalse((self.tmp / "evil.txt").exists())
        self.assertFalse((self.tmp.parent / "evil.txt").exists())

    def test_loading_employees_does_not_trigger_login_syncing(self):
        # a restore brings back exactly what was saved: loading an Employee must not re-run role syncing
        u = get_user_model().objects.create_user("lee", password="pw")
        Employee.objects.create(name="Lee", role="dispatcher", user=u)
        u.groups.clear()                                   # saved state: this login has no role group
        r = bk.make_backup(portable=True)
        bk.restore_backup(r.path, now=datetime(2026, 1, 1, 2, 0, 0))
        self.assertEqual(get_user_model().objects.get(username="lee").groups.count(), 0)


class AutoBackupTests(TransactionTestCase):
    def setUp(self):
        self.tmp = _Path(_tempfile.mkdtemp())
        self.ov = override_settings(BACKUP_DIR=self.tmp / "b", BACKUP_EXTRA_DIR="", MEDIA_ROOT=self.tmp / "m", CRM_AUTO_BACKUP=True)
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        _shutil.rmtree(self.tmp, ignore_errors=True)

    def test_makes_one_when_none_or_old_then_waits(self):
        now = datetime(2026, 10, 8, 12, 0, 0)
        self.assertTrue(bk.auto_backup_if_due(now, background=False))
        self.assertEqual(len(bk.list_backups()), 1)
        self.assertFalse(bk.auto_backup_if_due(now + timedelta(hours=5), background=False))
        self.assertTrue(bk.auto_backup_if_due(now + timedelta(hours=25), background=False))
        self.assertEqual(len(bk.list_backups()), 2)

    def test_off_by_default_setting(self):
        with override_settings(CRM_AUTO_BACKUP=False):
            self.assertFalse(bk.auto_backup_if_due(background=False))
            self.assertEqual(bk.list_backups(), [])


class MediaServingTests(TestCase):
    def setUp(self):
        self.tmp = _Path(_tempfile.mkdtemp())
        (self.tmp / "brand").mkdir()
        (self.tmp / "job_files").mkdir()
        (self.tmp / "brand" / "logo.png").write_bytes(b"\x89PNG")
        (self.tmp / "job_files" / "roof.jpg").write_bytes(b"jpg")
        (self.tmp / "job_files" / "page.html").write_text("<script>alert(1)</script>")
        (self.tmp.parent / "outside_secret.txt").write_text("secret")
        self.ov = override_settings(MEDIA_ROOT=self.tmp)
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        _shutil.rmtree(self.tmp, ignore_errors=True)

    def staff(self):
        self.client.force_login(get_user_model().objects.create_user("s", password="pw", is_staff=True))

    def test_brand_files_are_public_job_files_are_not(self):
        self.assertEqual(self.client.get("/media/brand/logo.png").status_code, 200)
        self.assertEqual(self.client.get("/media/job_files/roof.jpg").status_code, 404)
        self.staff()
        self.assertEqual(self.client.get("/media/job_files/roof.jpg").status_code, 200)

    def test_non_staff_login_is_not_enough(self):
        self.client.force_login(get_user_model().objects.create_user("n", password="pw", is_staff=False))
        self.assertEqual(self.client.get("/media/job_files/roof.jpg").status_code, 404)

    def test_cannot_walk_out_of_the_media_folder(self):
        self.staff()
        for bad in ("job_files/../../outside_secret.txt", "brand/../../outside_secret.txt", "..%2Foutside_secret.txt"):
            self.assertEqual(self.client.get("/media/" + bad).status_code, 404, bad)

    def test_html_uploads_download_and_never_run(self):
        self.staff()
        r = self.client.get("/media/job_files/page.html")
        self.assertIn("attachment", r["Content-Disposition"])
        self.assertIn("sandbox", r["Content-Security-Policy"])


# ---------------------------------------------------------------------------
# Job photos
# ---------------------------------------------------------------------------
import io as _io

from django.core.files.uploadedfile import SimpleUploadedFile

from . import photos as ph
from .models import JobFile


def make_image(size=(400, 300), fmt="JPEG", mode="RGB", exif_orientation=None, color=(200, 30, 30)):
    from PIL import Image

    im = Image.new(mode, size, color if mode == "RGB" else color + (128,))
    buf = _io.BytesIO()
    kw = {}
    if exif_orientation:
        ex = Image.Exif()
        ex[0x0112] = exif_orientation
        kw["exif"] = ex
    im.save(buf, fmt, **kw)
    return buf.getvalue()


def upload_of(data=None, name="p.jpg", ctype="image/jpeg", **kw):
    return SimpleUploadedFile(name, data if data is not None else make_image(**kw), content_type=ctype)


class PhotoBase(MyDayBase):
    def setUp(self):
        super().setUp()
        self.tmp = _Path(_tempfile.mkdtemp())
        self.ov = override_settings(MEDIA_ROOT=self.tmp)
        self.ov.enable()
        self.addCleanup(lambda: (self.ov.disable(), _shutil.rmtree(self.tmp, ignore_errors=True)))
        self.visit()
        self.office = self.staffer("office")
        self.sales = self.staffer("sales")
        self.dispatch = self.staffer("dispatcher")
        self.cy_user = get_user_model().objects.create_user("cy", password="pw", is_staff=True)
        self.cy.user = self.cy_user
        self.cy.save()

    def staffer(self, role):
        u = get_user_model().objects.create_user(f"s_{role}", password="pw")
        Employee.objects.create(name=f"S {role}", role=role, user=u)
        return u

    def upload(self, client=None, job=None, **extra):
        data = {"job": (job or self.job1).pk, "photo": upload_of(), **extra}
        return (client or self.client).post(reverse("photo_upload"), data)

    def make(self, user=None, job=None, **kw):
        return ph.save_photo(job or self.job1, user or self.al_user, upload_of(), **kw)


class PhotoImageTests(TestCase):
    def test_big_picture_is_shrunk_and_a_thumbnail_made(self):
        from PIL import Image
        main, thumb = ph.process_image(upload_of(size=(4000, 3000)))
        a, t = Image.open(_io.BytesIO(main)), Image.open(_io.BytesIO(thumb))
        self.assertEqual((a.format, max(a.size)), ("JPEG", 2000))
        self.assertEqual(max(t.size), 480)

    def test_small_picture_is_not_enlarged(self):
        from PIL import Image
        main, _ = ph.process_image(upload_of(size=(300, 200)))
        self.assertEqual(Image.open(_io.BytesIO(main)).size, (300, 200))

    def test_phone_rotation_is_applied(self):
        from PIL import Image
        main, _ = ph.process_image(upload_of(size=(100, 50), exif_orientation=6))     # "rotate 90"
        self.assertEqual(Image.open(_io.BytesIO(main)).size, (50, 100))

    def test_transparent_png_becomes_a_plain_jpeg(self):
        from PIL import Image
        main, _ = ph.process_image(upload_of(make_image(mode="RGBA", fmt="PNG"), "x.png", "image/png"))
        self.assertEqual(Image.open(_io.BytesIO(main)).mode, "RGB")

    def test_things_that_are_not_pictures_are_refused(self):
        for data in (b"hello", b"<script>alert(1)</script>", b"", b"%PDF-1.4 fake"):
            with self.assertRaises(ph.PhotoError, msg=data):
                ph.process_image(upload_of(data, "evil.jpg"))

    def test_real_pictures_in_unlisted_formats_are_refused(self):
        for fmt in ("BMP", "TIFF", "ICO"):
            with self.assertRaises(ph.PhotoError, msg=fmt):
                ph.process_image(upload_of(make_image(size=(32, 32), fmt=fmt), "x.jpg"))

    def test_too_many_pixels_and_too_big_are_refused(self):
        with override_settings():
            old = ph.MAX_PIXELS
            ph.MAX_PIXELS = 1000
            try:
                with self.assertRaises(ph.PhotoError):
                    ph.process_image(upload_of(size=(100, 100)))
            finally:
                ph.MAX_PIXELS = old
        big = upload_of()
        big.size = ph.MAX_UPLOAD_BYTES + 1
        with self.assertRaises(ph.PhotoError):
            ph.process_image(big)

    def test_tags_are_cleaned_and_ordered(self):
        self.assertEqual(ph.clean_tags(["damage", "BEFORE", "nonsense", " after "]), "before,after,damage")
        self.assertEqual(ph.clean_tags("leak,leak,roof"), "leak")
        self.assertEqual(ph.clean_tags(None), "")

    def test_coordinates_and_times_are_sanity_checked(self):
        now = timezone.now()
        self.assertEqual(ph._clean_time(None, now), now)
        self.assertEqual(ph._clean_time((now + timedelta(days=2)).isoformat(), now), now)       # a wrong phone clock
        self.assertEqual(ph._clean_time((now - timedelta(days=30)).isoformat(), now), now)
        ok = (now - timedelta(hours=3)).isoformat()
        self.assertEqual(ph._clean_time(ok, now).isoformat(), ok)
        self.assertEqual(ph._clean_time("garbage", now), now)
        self.assertIsNone(ph._clean_coord("91", 90))
        self.assertIsNone(ph._clean_coord("nan", 90))
        self.assertEqual(ph._clean_coord("41.5", 90), 41.5)


class PhotoPermissionTests(PhotoBase):
    def test_who_can_view_add(self):
        self.assertTrue(ph.can_view(self.al_user, self.job1) and ph.can_add(self.al_user, self.job1))      # on a visit there
        self.assertFalse(ph.can_view(self.cy_user, self.job1) or ph.can_add(self.cy_user, self.job1))      # other crew
        self.assertFalse(ph.can_view(self.al_user, self.job2))                                              # a job they're not on
        for u in (self.office, self.sales):
            self.assertTrue(ph.can_view(u, self.job2) and ph.can_add(u, self.job2))
        self.assertTrue(ph.can_view(self.dispatch, self.job2))
        self.assertFalse(ph.can_add(self.dispatch, self.job2))                                              # dispatch only looks

    def test_cancelled_visit_does_not_grant_access(self):
        ScheduleEntry.objects.filter(job=self.job1).update(status="cancelled")
        self.assertFalse(ph.can_view(self.al_user, self.job1))

    def test_edit_and_delete_rules(self):
        p = self.make()
        now = timezone.now()
        self.assertTrue(ph.can_edit(self.al_user, p))
        self.assertFalse(ph.can_edit(self.cy_user, p))
        self.assertTrue(ph.can_edit(self.office, p))
        self.assertTrue(ph.can_delete(self.al_user, p, now))                                  # own, just taken
        self.assertFalse(ph.can_delete(self.al_user, p, now + timedelta(minutes=16)))         # too late
        self.assertFalse(ph.can_delete(self.sales, p, now))                                   # sales has no delete permission
        self.assertTrue(ph.can_delete(self.client_owner(), p, now))

    def client_owner(self):
        u = get_user_model().objects.create_user("own", password="pw")
        Employee.objects.create(name="Owner", role="owner", user=u)
        return u


class PhotoEndpointTests(PhotoBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.al_user)

    def test_crew_member_uploads_to_their_job(self):
        r = self.upload(tags="before,damage", lat="41.9", lng="-87.6", visit=ScheduleEntry.objects.first().pk)
        self.assertEqual(r.status_code, 200, r.content)
        p = JobFile.objects.get()
        self.assertEqual((p.kind, p.job_id, p.uploaded_by_id, p.tags), ("photo", self.job1.pk, self.al_user.pk, "before,damage"))
        self.assertEqual((p.latitude, p.longitude), (41.9, -87.6))
        self.assertTrue(p.file.name.endswith(".jpg") and p.thumb.name.endswith(".jpg"))
        self.assertTrue(_Path(p.file.path).exists() and _Path(p.thumb.path).exists())
        self.assertEqual(p.visit_id, ScheduleEntry.objects.first().pk)

    def test_cannot_upload_to_a_job_they_are_not_on(self):
        r = self.upload(job=self.job2)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(JobFile.objects.count(), 0)

    def test_stranger_without_perms_is_refused(self):
        self.client.force_login(self.cy_user)
        self.assertEqual(self.upload().status_code, 403)

    def test_bad_requests(self):
        self.assertEqual(self.client.post(reverse("photo_upload"), {"job": self.job1.pk}).status_code, 400)             # no file
        self.assertEqual(self.client.post(reverse("photo_upload"), {"photo": upload_of()}).status_code, 400)            # no job
        r = self.client.post(reverse("photo_upload"), {"job": self.job1.pk, "photo": upload_of(b"nope", "x.jpg")})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(JobFile.objects.count(), 0)
        self.assertEqual(self.client.get(reverse("photo_upload")).status_code, 405)

    def test_a_visit_from_another_job_is_ignored(self):
        other = self.visit(job=self.job2)
        self.upload(visit=other.pk)
        self.assertIsNone(JobFile.objects.get().visit_id)

    def test_wild_time_and_place_are_not_trusted(self):
        self.upload(taken_at=(timezone.now() + timedelta(days=400)).isoformat(), lat="999", lng="5")
        p = JobFile.objects.get()
        self.assertLess(abs((p.taken_at - timezone.now()).total_seconds()), 60)
        self.assertEqual((p.latitude, p.longitude), (None, None))

    def test_several_files_at_once_and_a_bad_one_among_them(self):
        r = self.client.post(reverse("photo_upload"), {"job": self.job1.pk, "photo": [upload_of(), upload_of(b"junk", "j.jpg"), upload_of()]})
        body = r.json()
        self.assertEqual((len(body["photos"]), len(body["errors"])), (2, 1))

    def test_update_tags_and_caption(self):
        p = self.make()
        r = self.client.post(reverse("photo_update", args=[p.pk]), '{"tags": ["after", "bogus", "leak"], "caption": "  Fixed it  "}', content_type="application/json")
        self.assertEqual(r.status_code, 200)
        p.refresh_from_db()
        self.assertEqual((p.tags, p.caption), ("after,leak", "Fixed it"))

    def test_only_the_uploader_or_office_can_change_a_photo(self):
        p = self.make()
        bo_user = get_user_model().objects.create_user("bo", password="pw", is_staff=True)
        self.bo.user = bo_user
        self.bo.save()
        self.client.force_login(bo_user)                                        # same crew, but not their photo
        r = self.client.post(reverse("photo_update", args=[p.pk]), '{"caption": "mine now"}', content_type="application/json")
        self.assertEqual(r.status_code, 403)
        self.client.force_login(self.office)
        r = self.client.post(reverse("photo_update", args=[p.pk]), '{"caption": "ok"}', content_type="application/json")
        self.assertEqual(r.status_code, 200)

    def test_markup_keeps_the_original_and_can_be_removed(self):
        p = self.make()
        orig, thumb0 = p.file.name, p.thumb.name
        r = self.client.post(reverse("photo_annotate", args=[p.pk]), {"image": upload_of(color=(0, 0, 255))})
        self.assertEqual(r.status_code, 200, r.content)
        p.refresh_from_db()
        self.assertTrue(p.annotated and p.file.name == orig and p.thumb.name != thumb0)
        self.assertFalse(_Path(self.tmp / thumb0).exists())                     # old thumbnail cleaned up
        self.assertTrue(r.json()["photo"]["marked"])
        r = self.client.post(reverse("photo_annotate", args=[p.pk]), {"reset": "1"})
        p.refresh_from_db()
        self.assertFalse(p.annotated)
        self.assertTrue(_Path(p.file.path).exists() and _Path(p.thumb.path).exists())

    def test_delete_removes_the_files(self):
        p = self.make()
        paths = [_Path(p.file.path), _Path(p.thumb.path)]
        self.assertEqual(self.client.post(reverse("photo_delete", args=[p.pk])).status_code, 200)
        self.assertEqual(JobFile.objects.count(), 0)
        self.assertFalse(any(x.exists() for x in paths))

    def test_cannot_delete_after_the_window_or_someone_elses(self):
        p = self.make()
        JobFile.objects.filter(pk=p.pk).update(created_at=timezone.now() - timedelta(minutes=30))
        self.assertEqual(self.client.post(reverse("photo_delete", args=[p.pk])).status_code, 403)
        self.assertEqual(JobFile.objects.count(), 1)

    def test_only_photos_are_touched_by_these_endpoints(self):
        f = JobFile.objects.create(job=self.job1, kind="contract", file="job_files/x.pdf")
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(reverse("photo_delete", args=[f.pk])).status_code, 404)


class PhotoPagesTests(PhotoBase):
    def test_gallery_for_crew_office_and_not_strangers(self):
        self.make()
        self.client.force_login(self.al_user)
        r = self.client.get(reverse("job_photos", args=[self.job1.pk]) + "?camera=1")
        self.assertContains(r, 'id="ph-config"')
        self.assertEqual(r.context["config"]["openCamera"], True)
        self.assertTrue(r.context["config"]["canAdd"])
        self.assertEqual(len(r.context["config"]["photos"]), 1)
        self.assertEqual(self.client.get(reverse("job_photos", args=[self.job2.pk])).status_code, 403)
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(reverse("job_photos", args=[self.job1.pk])).status_code, 403)
        self.client.force_login(self.dispatch)
        r = self.client.get(reverse("job_photos", args=[self.job1.pk]))
        self.assertEqual((r.status_code, r.context["config"]["canAdd"]), (200, False))

    def test_photo_files_need_a_login(self):
        p = self.make()
        self.assertEqual(self.client.get(p.file.url if p.file.url.startswith("/") else "/" + p.file.url).status_code, 404)
        self.client.force_login(self.al_user)
        r = self.client.get("/" + p.thumb.url.lstrip("/"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "image/jpeg")

    def test_report_lists_chosen_photos_only_and_only_this_jobs(self):
        a, b = self.make(tags="before"), self.make(tags="after", caption="Done well")
        other = ph.save_photo(self.job2, self.office, upload_of())
        self.client.force_login(self.office)
        r = self.client.get(reverse("photo_report", args=[self.job1.pk]) + f"?ids={a.pk},{other.pk}")
        self.assertEqual(r.context["count"], 1)                                  # the other job's photo is not included
        r = self.client.get(reverse("photo_report", args=[self.job1.pk]))
        self.assertEqual(r.context["count"], 2)
        self.assertContains(r, "Done well")
        self.assertContains(r, "Before")
        self.assertContains(r, "window.print()")
        self.assertEqual(self.client.get(reverse("photo_report", args=[self.job1.pk]) + "?ids=999999").status_code, 404)    # asked for photos that are not there

    def test_report_permissions_and_empty(self):
        self.make()
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(reverse("photo_report", args=[self.job1.pk])).status_code, 403)
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(reverse("photo_report", args=[self.job2.pk])).status_code, 404)

    def test_my_day_has_a_photos_button_that_opens_the_camera(self):
        v = ScheduleEntry.objects.get()
        self.client.force_login(self.al_user)
        r = self.client.get(reverse("myday"))
        self.assertContains(r, f"{reverse('job_photos', args=[self.job1.pk])}?camera=1&amp;visit={v.pk}")

    def test_job_page_links_to_the_gallery(self):
        self.make()
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:core_job_change", args=[self.job1.pk]) + "?edit=1")
        self.assertContains(r, reverse("job_photos", args=[self.job1.pk]))
        self.assertContains(r, "1 photo")


# ---- Cloudflare R2 (cloud file storage) ---------------------------------------------------------------
import subprocess as _subprocess  # noqa: E402
import sys as _sys  # noqa: E402
from django.core.files.base import ContentFile as _ContentFile  # noqa: E402
from django.core.files.storage import InMemoryStorage as _InMemoryStorage  # noqa: E402

from django.conf import settings  # noqa: E402

from . import cloud as cl  # noqa: E402
from . import views  # noqa: E402


class FakeCloudStorage(_InMemoryStorage):
    """Stands in for the R2 bucket: files in memory, and the same extra methods core.storage.R2Storage has."""

    def signed_url(self, name, expire=900, filename=None, content_type=None, attachment=False):
        return f"https://bucket.example/{name}?sig=abc&expire={expire}&type={content_type}&attachment={int(bool(attachment))}"


class FlakyCloudStorage(FakeCloudStorage):
    def _save(self, name, content):
        if "bad" in name:
            raise OSError("InvalidAccessKeyId: the keys are wrong")
        return super()._save(name, content)


def cloud_settings(backend="core.tests.FakeCloudStorage"):
    return override_settings(STORAGES={
        "default": {"BACKEND": backend},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }, R2_BUCKET="topsidecrm")


class CloudBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.cov = cloud_settings()
        self.cov.enable()
        self.addCleanup(self.cov.disable)
        self.client.force_login(self.al_user)

    def put_local(self, name, data=b"old"):
        f = self.tmp / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        return f


class CloudStorageTests(CloudBase):
    def test_new_photos_go_to_the_bucket_not_the_disk(self):
        self.assertTrue(cl.active())
        self.assertEqual(self.upload().status_code, 200)
        p = JobFile.objects.get()
        store = cl.storage()
        self.assertTrue(store.exists(p.file.name) and store.exists(p.thumb.name))
        self.assertEqual(cl.local_names(), [])
        self.assertTrue(p.file.url.startswith("/media/"), "pages must keep using the CRM's own address, not the bucket's")

    def test_staff_get_a_short_lived_private_link(self):
        p = self.make()
        r = self.client.get("/media/" + p.file.name)
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].startswith("https://bucket.example/job_files/"))
        self.assertIn("expire=900", r["Location"])
        self.assertIn("type=None&attachment=0", r["Location"])                 # a plain picture: no overrides asked of the bucket
        self.assertIn("private", r["Cache-Control"])

    def test_no_login_no_link(self):
        p = self.make()
        self.client.logout()
        self.assertEqual(self.client.get("/media/" + p.file.name).status_code, 404)
        self.assertEqual(self.client.get("/media/" + p.file.name + "?proxy=1").status_code, 404)

    def test_documents_are_offered_as_downloads(self):
        cl.storage().save("job_files/x/page.html", _ContentFile(b"<script>alert(1)</script>"))
        cl.storage().save("job_files/x/logo.svg", _ContentFile(b"<svg onload='alert(1)'/>"))
        cl.storage().save("job_files/x/scan.pdf", _ContentFile(b"%PDF"))
        self.assertIn("type=text/html&attachment=1", self.client.get("/media/job_files/x/page.html")["Location"])
        self.assertIn("attachment=1", self.client.get("/media/job_files/x/logo.svg")["Location"])
        self.assertIn("attachment=0", self.client.get("/media/job_files/x/scan.pdf")["Location"])

    def test_edit_mode_passes_the_picture_through_on_our_own_address(self):
        p = self.make()
        r = self.client.get("/media/" + p.file.name + "?edit=123")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "image/jpeg")
        self.assertIn("sandbox", r["Content-Security-Policy"])
        self.assertEqual(b"".join(r.streaming_content)[:2], b"\xff\xd8")
        self.assertEqual(self.client.get("/media/job_files/2026/01/missing.jpg?proxy=1").status_code, 404)

    def test_logos_stay_public_and_on_our_address(self):
        cl.storage().save("brand/logo.png", _ContentFile(b"\x89PNG"))
        self.client.logout()
        r = self.client.get("/media/brand/logo.png")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(b"".join(r.streaming_content), b"\x89PNG")
        self.assertIn("public", r["Cache-Control"])

    def test_odd_paths_are_refused(self):
        for bad in ("a/../b.jpg", "/etc/passwd", "a//b.jpg", "a\\b.jpg", "./a.jpg"):
            self.assertEqual(self._status(bad), 404, bad)

    def _req(self):
        from django.test import RequestFactory
        r = RequestFactory().get("/x")
        r.user = self.al_user
        return r

    def _status(self, path):
        from django.http import Http404
        try:
            return views.media_file(self._req(), path).status_code
        except Http404:
            return 404

    def test_a_file_only_on_the_disk_is_still_served_until_it_is_copied(self):
        self.put_local("job_files/old.jpg", b"\xff\xd8old")
        r = self.client.get("/media/job_files/old.jpg")
        self.assertEqual((r.status_code, b"".join(r.streaming_content)), (200, b"\xff\xd8old"))
        self.assertEqual(cl.pending(), [("job_files/old.jpg", 5)])
        res = cl.copy_to_cloud()
        self.assertEqual((res["copied"], res["failed"], res["remaining"]), (1, [], 0))
        self.assertEqual(cl.pending(), [])
        self.assertEqual(self.client.get("/media/job_files/old.jpg").status_code, 302)       # now sent from the bucket
        self.assertTrue((self.tmp / "job_files/old.jpg").exists(), "copying never deletes")

    def test_copy_stops_when_time_is_up_and_carries_on_next_time(self):
        for i in range(4):
            self.put_local(f"job_files/f{i}.jpg", b"x" * (i + 1))
        ticks = iter(x * 0.6 for x in range(100))
        res = cl.copy_to_cloud(budget_seconds=1, now=lambda: next(ticks))
        self.assertEqual((res["copied"], res["remaining"]), (1, 3))
        res = cl.copy_to_cloud()
        self.assertEqual((res["copied"], res["remaining"]), (3, 0))
        self.assertEqual(cl.pending(), [])

    def test_a_half_copied_file_is_replaced(self):
        self.put_local("job_files/a.jpg", b"whole file")
        cl.storage().save("job_files/a.jpg", _ContentFile(b"whol"))
        self.assertEqual(cl.pending(), [("job_files/a.jpg", 10)])
        cl.copy_to_cloud()
        self.assertEqual(cl.storage().size("job_files/a.jpg"), 10)

    def test_one_bad_file_does_not_stop_the_rest(self):
        with cloud_settings("core.tests.FlakyCloudStorage"):
            self.put_local("job_files/bad.jpg")
            self.put_local("job_files/good.jpg")
            res = cl.copy_to_cloud()
            self.assertEqual(res["copied"], 1)
            self.assertEqual([n for n, _ in res["failed"]], ["job_files/bad.jpg"])
            self.assertIn("refused the keys", res["failed"][0][1])
            self.assertEqual(res["remaining"], 0)

    def test_freeing_the_disk_only_removes_files_that_are_safely_in_the_bucket(self):
        self.put_local("job_files/safe.jpg", b"1234")
        self.put_local("job_files/new/unsafe.jpg", b"5678")
        cl.storage().save("job_files/safe.jpg", _ContentFile(b"1234"))
        self.assertEqual(cl.remove_copied_local(), 1)
        self.assertEqual(cl.local_names(), ["job_files/new/unsafe.jpg"])

    def test_connection_check(self):
        ok, msg = cl.test_connection()
        self.assertTrue(ok, msg)
        self.assertIn("topsidecrm", msg)
        self.assertEqual(cl.remote_sizes(), {}, "the check cleans up after itself")
        with cloud_settings("core.tests.FlakyCloudStorage"):
            with mock.patch.object(FlakyCloudStorage, "_save", side_effect=OSError("InvalidAccessKeyId")):
                ok, msg = cl.test_connection()
        self.assertFalse(ok)
        self.assertIn("refused the keys", msg)

    def test_connection_check_when_not_switched_on(self):
        with override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                                         "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}):
            self.assertFalse(cl.active())
            ok, msg = cl.test_connection()
            self.assertFalse(ok)
            self.assertIn("not switched on", msg)
            self.assertEqual(cl.pending(), [])
            with self.assertRaises(RuntimeError):
                cl.copy_to_cloud()

    def test_markup_and_delete_work_in_the_bucket(self):
        p = self.make()
        names = {p.file.name, p.thumb.name}
        ph.save_annotation(p, upload_of(color=(0, 0, 255)))
        p.refresh_from_db()
        self.assertTrue(p.annotated and cl.storage().exists(p.annotated.name))
        names |= {p.annotated.name}
        ph.clear_annotation(p)
        p.refresh_from_db()
        self.assertEqual(len(cl.remote_sizes()), 2, "the marked-up copy and old thumbnail are gone")
        ph.delete_photo(p)
        self.assertEqual(cl.remote_sizes(), {})

    def test_backups_do_not_try_to_zip_the_bucket(self):
        self.put_local("job_files/old.jpg")
        with override_settings(BACKUP_DIR=self.tmp / "b", BACKUP_EXTRA_DIR=""):
            r = bk.make_backup(include_media=True)
            self.assertNotIn("media/job_files/old.jpg", _zipfile.ZipFile(r.path).namelist())


class CloudPageTests(CloudBase):
    def setUp(self):
        super().setUp()
        self.bov = override_settings(BACKUP_DIR=self.tmp / "b", BACKUP_EXTRA_DIR="")
        self.bov.enable()
        self.addCleanup(self.bov.disable)
        u = get_user_model().objects.create_user("own", password="pw")
        Employee.objects.create(name="Owner", role="owner", user=u)
        self.owner = u

    def test_only_the_owner_can_use_the_buttons(self):
        for who in (self.office, self.sales, self.dispatch, self.al_user):
            self.client.force_login(who)
            for a in ("test", "copy", "free"):
                self.assertEqual(self.client.post(reverse("cloud_action", args=[a])).status_code, 403, (who, a))
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("cloud_action", args=["test"])).status_code, 404)           # buttons only
        self.assertEqual(self.client.post(reverse("cloud_action", args=["explode"])).status_code, 404)

    def test_backups_page_describes_the_bucket(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("backups"))
        self.assertContains(r, "private Cloudflare R2 bucket")
        self.assertContains(r, "topsidecrm")
        self.assertNotContains(r, "Include uploaded files")

    def test_test_button_reports_success_and_failure(self):
        self.client.force_login(self.owner)
        r = self.client.post(reverse("cloud_action", args=["test"]), follow=True)
        self.assertContains(r, "Connected.")
        with mock.patch.object(FakeCloudStorage, "_save", side_effect=OSError("NoSuchBucket")):
            r = self.client.post(reverse("cloud_action", args=["test"]), follow=True)
        self.assertContains(r, "bucket name was not found")

    def test_copy_button_then_free_the_disk(self):
        self.put_local("job_files/old.jpg", b"abc")
        self.client.force_login(self.owner)
        page = self.client.get(reverse("backups"))
        self.assertContains(page, "1 older file still on the server")
        self.assertEqual(self.client.post(reverse("cloud_action", args=["free"]), follow=True).status_code, 200)
        self.assertTrue((self.tmp / "job_files/old.jpg").exists(), "nothing is removed before it is copied")
        r = self.client.post(reverse("cloud_action", args=["copy"]), follow=True)
        self.assertContains(r, "Copied 1 file")
        self.assertContains(r, "Everything that was saved on the server")
        self.assertContains(self.client.get(reverse("backups")), "Free up the disk")
        r = self.client.post(reverse("cloud_action", args=["free"]), follow=True)
        self.assertContains(r, "Removed 1 copied file")
        self.assertFalse((self.tmp / "job_files/old.jpg").exists())

    def test_half_set_up_is_called_out_for_the_owner_only(self):
        with override_settings(R2_MISSING=["R2_SECRET_ACCESS_KEY"],
                               STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                                         "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}):
            self.client.force_login(self.owner)
            self.assertContains(self.client.get(reverse("backups")), "R2_SECRET_ACCESS_KEY")
            self.assertContains(self.client.get(reverse("dashboard")), "only partly set up")
            self.client.force_login(self.office)
            self.assertNotContains(self.client.get(reverse("dashboard")), "only partly set up")

    def test_command_copies_and_can_free_the_disk(self):
        self.put_local("job_files/old.jpg", b"abc")
        out = StringIO()
        call_command("copy_media_to_cloud", "--remove-local", stdout=out)
        self.assertIn("Copied 1 file", out.getvalue())
        self.assertEqual(cl.local_names(), [])
        self.assertTrue(cl.storage().exists("job_files/old.jpg"))
        with self.assertRaises(Exception):
            with override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                                             "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}):
                call_command("copy_media_to_cloud", stdout=StringIO())


class R2SettingsTests(TestCase):
    """The switch lives in config/settings.py and reads the host's environment settings."""

    ALL = {"R2_ACCOUNT_ID": "abc123", "R2_ACCESS_KEY_ID": "k", "R2_SECRET_ACCESS_KEY": "s", "R2_BUCKET": "topsidecrm"}

    def ask(self, **env):
        import os
        base = {k: v for k, v in os.environ.items() if not k.startswith("R2_") and k != "DJANGO_DEBUG"}
        code = ("import os; os.environ['DJANGO_SETTINGS_MODULE']='config.settings'\n"
                "from django.conf import settings as s\n"
                "d=s.STORAGES['default']\n"
                "print(d['BACKEND']); print(','.join(s.R2_MISSING)); print(d.get('OPTIONS',{}).get('endpoint_url',''))")
        out = _subprocess.run([_sys.executable, "-c", code], cwd=str(settings.BASE_DIR), env={**base, **env},
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip().splitlines() + [""] * 3

    def test_all_four_values_switch_it_on(self):
        backend, missing, endpoint = self.ask(**self.ALL)[:3]
        self.assertEqual(backend, "core.storage.R2Storage")
        self.assertEqual(missing, "")
        self.assertEqual(endpoint, "https://abc123.r2.cloudflarestorage.com")

    def test_nothing_set_keeps_the_disk(self):
        backend, missing = self.ask()[:2]
        self.assertEqual(backend, "django.core.files.storage.FileSystemStorage")
        self.assertEqual(missing.count("R2_"), 4)

    def test_three_of_four_keeps_the_disk_and_names_what_is_missing(self):
        env = dict(self.ALL)
        del env["R2_SECRET_ACCESS_KEY"]
        backend, missing = self.ask(**env)[:2]
        self.assertEqual(backend, "django.core.files.storage.FileSystemStorage")
        self.assertEqual(missing, "R2_SECRET_ACCESS_KEY")


# ---- Printable and emailable estimates ---------------------------------------------------------------
from django.contrib.admin.models import LogEntry as _LogEntry  # noqa: E402
from django.core import mail as _mail  # noqa: E402

from . import estimates as est_mod  # noqa: E402
from .models import Estimate, EstimateLine, PriceBookItem  # noqa: E402

LOCMEM = {"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}


class EstimateBase(TestCase):
    def setUp(self):
        stage = StageDefinition.objects.create(key="lead", label="Lead")
        self.contact = Contact.objects.create(name="Pat Customer", phone="501-555-0100", email="pat@example.com")
        site = Property.objects.create(contact=self.contact, address="12 Oak St", city="Little Rock", state="AR", zip_code="72201")
        self.job = Job.objects.create(site=site, primary_contact=self.contact, stage=stage)
        brand = BrandSettings(company_name="Acme Roofing", primary_color="#1d4ed8", company_phone="501-555-0199",
                              company_email="office@acme.test", company_address="1 Shop Rd, Little Rock, AR", license_number="LIC-4242",
                              estimate_terms="50% deposit due at signing. Balance due on completion.")
        brand.save()
        self.est = Estimate.objects.create(job=self.job, version=1, tax_rate=Decimal("0.0825"), notes="Tear off one layer.\nNew ice and water at eaves.")
        EstimateLine.objects.create(estimate=self.est, description="Architectural shingles", quantity=Decimal("20"), unit_price_cents=45000, unit_cost_cents=31234, sort_order=1)
        EstimateLine.objects.create(estimate=self.est, description="Pipe boots", quantity=Decimal("1"), unit_price_cents=35050, unit_cost_cents=4321, sort_order=2)
        U = get_user_model()
        self.boss = U.objects.create_superuser("boss", "b@x.com", "pw")
        self.office = U.objects.create_user("off", password="pw")
        Employee.objects.create(name="Off", role="office", user=self.office)
        self.laborer = U.objects.create_user("lab", password="pw")
        Employee.objects.create(name="Lab", role="laborer", user=self.laborer)
        self.client.force_login(self.boss)

    def page(self, est=None, **q):
        url = reverse("estimate_print", args=[(est or self.est).pk])
        return self.client.get(url, q)

    def tier(self, tier, version=1, price=100000):
        e = Estimate.objects.create(job=self.job, version=version, tier=tier)
        EstimateLine.objects.create(estimate=e, description=f"{tier} roof", quantity=1, unit_price_cents=price)
        return e


class EstimatePrintTests(EstimateBase):
    def test_page_has_the_company_customer_lines_and_totals(self):
        r = self.page()
        self.assertEqual(r.status_code, 200)
        for text in ("Acme Roofing", "501-555-0199", "office@acme.test", "LIC-4242", "Pat Customer", "pat@example.com",
                     "12 Oak St, Little Rock, AR, 72201", "Architectural shingles", "Pipe boots", "$9,000.00", "$350.50",
                     "$9,350.50", "Tax (8.25%)", "$771.42", "$10,121.92", "Tear off one layer.", "50% deposit due at signing",
                     f"No. {self.job.job_number}-1", "Customer signature", "Valid until"):
            self.assertContains(r, text)
        self.assertEqual(self.est.total_cents, 1012192)

    def test_cost_and_margin_are_never_shown(self):
        r = self.page()
        for secret in ("312.34", "43.21", "6,246.80", "6246.8", "31234", "4321"):
            self.assertNotContains(r, secret, msg_prefix=secret)

    def test_no_tax_row_when_there_is_no_tax(self):
        self.est.tax_rate = 0
        self.est.save()
        self.assertNotContains(self.page(), "Tax (")

    def test_validity_follows_the_brand_setting(self):
        b = BrandSettings.objects.get(pk=1)
        b.estimate_valid_days = 0
        b.save()
        self.assertNotContains(self.page(), "Valid until")

    def test_good_better_best_print_together(self):
        g, b, bst = self.tier("good", 2, 800000), self.tier("better", 2, 1000000), self.tier("best", 2, 1300000)
        other = self.tier("good", 3, 555500)
        r = self.page(est=b)
        self.assertEqual([o["label"] for o in r.context["doc"]["options"]], ["Good", "Better", "Best"])
        for t in ("good roof", "better roof", "best roof", "$13,000.00", "Option chosen"):
            self.assertContains(r, t)
        self.assertNotContains(r, "$5,555.00")                                 # another version is not mixed in
        one = self.page(est=b, only="1")
        self.assertEqual([o["label"] for o in one.context["doc"]["options"]], ["Better"])
        self.assertNotContains(one, "good roof")
        self.assertNotContains(self.page(), "Option chosen")                    # a single estimate has no options

    def test_text_from_people_is_escaped(self):
        EstimateLine.objects.create(estimate=self.est, description="<script>alert(1)</script>", quantity=1, unit_price_cents=100)
        self.est.notes = "<img src=x onerror=alert(2)>"
        self.est.save()
        r = self.page()
        self.assertNotContains(r, "<script>alert(1)")
        self.assertNotContains(r, "<img src=x")
        self.assertContains(r, "&lt;script&gt;")

    def test_who_may_open_it(self):
        self.client.force_login(self.laborer)
        self.assertEqual(self.page().status_code, 403)
        self.client.force_login(self.office)
        self.assertEqual(self.page().status_code, 200)
        self.client.logout()
        self.assertEqual(self.page().status_code, 302)                          # to the login page
        self.assertEqual(self.client.get(reverse("estimate_print", args=[99999])).status_code, 302)

    def test_missing_estimate_is_a_404(self):
        self.assertEqual(self.client.get(reverse("estimate_print", args=[99999])).status_code, 404)

    def test_buttons_and_fields_are_on_the_admin_pages(self):
        link = reverse("estimate_print", args=[self.est.pk])
        self.assertContains(self.client.get(reverse("admin:core_estimate_change", args=[self.est.pk])), link)
        self.assertContains(self.client.get(reverse("admin:core_job_change", args=[self.job.pk]) + "?edit=1"), link)
        brand = self.client.get(reverse("admin:core_brandsettings_change", args=[1]))
        for name in ("company_phone", "license_number", "estimate_terms", "estimate_valid_days"):
            self.assertContains(brand, f'name="{name}"')
        r = self.client.get(reverse("admin:core_estimate_add"))
        self.assertContains(r, "Save the estimate first")


@override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test")
class EstimateEmailTests(EstimateBase):
    def send(self, est=None, **kw):
        data = {"to": "pat@example.com", "subject": "Your roof estimate", "message": "Hi Pat,\nHere you go.", **kw}
        return self.client.post(reverse("estimate_email", args=[(est or self.est).pk]), data, follow=True)

    def test_it_sends_a_branded_email_and_records_it(self):
        r = self.send()
        self.assertContains(r, "Emailed to pat@example.com")
        self.assertEqual(len(_mail.outbox), 1)
        m = _mail.outbox[0]
        self.assertEqual(m.to, ["pat@example.com"])
        self.assertEqual(m.subject, "Your roof estimate")
        self.assertIn("Acme Roofing", m.from_email)
        self.assertIn("crm@acme.test", m.from_email)
        self.assertEqual(m.reply_to, ["office@acme.test"])
        html = m.alternatives[0].content
        for text in ("Architectural shingles", "$10,121.92", "#1d4ed8", "Hi Pat,<br>Here you go.", "LIC-4242", "50% deposit due"):
            self.assertIn(text, html)
        self.assertIn("TOTAL $10,121.92", m.body)
        for secret in ("312.34", "43.21"):
            self.assertNotIn(secret, html + m.body)
        c = Communication.objects.get()
        self.assertEqual((c.channel, c.direction, c.job_id, c.contact_id), ("email", "out", self.job.pk, self.contact.pk))
        self.assertIn("pat@example.com", c.body)
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "sent")
        self.assertIsNotNone(self.est.sent_at)
        self.assertTrue(_LogEntry.objects.filter(object_id=str(self.est.pk), change_message__contains="Emailed to").exists())

    def test_all_options_go_in_one_email_and_all_become_sent(self):
        g, b = self.tier("good", 2), self.tier("better", 2)
        self.send(est=g)
        html = _mail.outbox[0].alternatives[0].content
        self.assertIn("good roof", html)
        self.assertIn("better roof", html)
        for e in (g, b):
            e.refresh_from_db()
            self.assertEqual(e.status, "sent")

    def test_accepted_estimates_stay_accepted(self):
        self.est.status = "accepted"
        self.est.save()
        self.send()
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "accepted")

    def test_bad_address_sends_nothing_and_changes_nothing(self):
        r = self.send(to="not-an-address")
        self.assertContains(r, "doesn&#x27;t look like an email address")
        self.assertEqual((len(_mail.outbox), Communication.objects.count()), (0, 0))
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "draft")

    def test_a_refused_message_shows_the_servers_reason(self):
        import smtplib
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=smtplib.SMTPDataError(450, b"The domain is not verified")):
            r = self.send()
        self.assertContains(r, "SMTPDataError: 450 The domain is not verified")

    def test_a_failed_send_changes_nothing(self):
        import smtplib
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=smtplib.SMTPAuthenticationError(535, b"bad password")):
            r = self.send()
        self.assertContains(r, "could not be sent")
        self.assertContains(r, "SMTPAuthenticationError: 535")           # the server's reply is shown so the cause can be found
        self.assertEqual(Communication.objects.count(), 0)
        self.est.refresh_from_db()
        self.assertEqual((self.est.status, self.est.sent_at), ("draft", None))

    def test_subject_cannot_smuggle_extra_headers(self):
        self.send(subject="Hello\r\nBcc: evil@example.com")
        self.assertEqual(_mail.outbox[0].subject, "Hello Bcc: evil@example.com")
        self.assertEqual(_mail.outbox[0].bcc, [])

    def test_message_and_descriptions_are_escaped_in_the_email(self):
        EstimateLine.objects.create(estimate=self.est, description="<b>bold</b>", quantity=1, unit_price_cents=100)
        self.send(message="<script>x</script>")
        html = _mail.outbox[0].alternatives[0].content
        self.assertNotIn("<script>x", html)
        self.assertNotIn("<b>bold</b>", html)

    def test_only_people_who_may_edit_estimates_can_send(self):
        self.client.force_login(self.laborer)
        self.assertEqual(self.send().status_code, 403)
        viewer = get_user_model().objects.create_user("v", password="pw", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_estimate"))
        self.client.force_login(viewer)
        self.assertEqual(self.page().status_code, 200)
        self.assertNotContains(self.page(), "Email to customer")
        self.assertEqual(self.client.post(reverse("estimate_email", args=[self.est.pk]), {"to": "a@b.co"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("estimate_email", args=[self.est.pk])).status_code, 405)
        self.assertEqual(len(_mail.outbox), 0)

    def test_the_form_is_prefilled_from_the_customer(self):
        r = self.page()
        self.assertEqual(r.context["to"], "pat@example.com")
        self.assertContains(r, "Your roof estimate from Acme Roofing")
        self.assertContains(r, "Hi Pat,")
        self.assertContains(r, 'action="%s"' % reverse("estimate_email", args=[self.est.pk]))

    @override_settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}})
    def test_when_mail_is_not_set_up_the_page_says_so_and_offers_a_mailto(self):
        r = self.page()
        self.assertContains(r, "Email isn't set up yet")
        self.assertContains(r, "mailto:pat@example.com")
        self.assertNotContains(r, 'name="message"')
        r = self.send()
        self.assertContains(r, "Email is not set up yet")
        self.assertEqual(Communication.objects.count(), 0)


class MailSettingsTests(TestCase):
    def ask(self, **env):
        import os
        base = {k: v for k, v in os.environ.items() if not k.startswith("CRM_SMTP") and k not in ("CRM_EMAIL_FROM", "DJANGO_DEBUG")}
        code = ("import os; os.environ['DJANGO_SETTINGS_MODULE']='config.settings'\n"
                "from django.conf import settings as s\n"
                "d=s.MAILERS['default']; o=d.get('OPTIONS',{})\n"
                "print(d['BACKEND']); print(o.get('host'), o.get('port'), o.get('username'), o.get('use_tls')); print(s.DEFAULT_FROM_EMAIL)")
        out = _subprocess.run([_sys.executable, "-c", code], cwd=str(settings.BASE_DIR), env={**base, **env}, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip().splitlines()

    def test_without_settings_email_only_prints_to_the_console(self):
        backend, opts, sender = self.ask()
        self.assertTrue(backend.endswith("console.EmailBackend"))
        self.assertEqual(sender, "crm@localhost")

    def test_smtp_settings_switch_real_sending_on(self):
        backend, opts, sender = self.ask(CRM_SMTP_HOST="smtp.example.com", CRM_SMTP_USER="office@acme.test", CRM_SMTP_PASSWORD="pw")
        self.assertTrue(backend.endswith("smtp.EmailBackend"))
        self.assertEqual(opts, "smtp.example.com 587 office@acme.test True")
        self.assertEqual(sender, "office@acme.test")
        _, opts, sender = self.ask(CRM_SMTP_HOST="h", CRM_SMTP_PORT="465", CRM_SMTP_TLS="0", CRM_SMTP_USER="u", CRM_EMAIL_FROM="estimates@acme.test")
        self.assertEqual(opts, "h 465 u False")
        self.assertEqual(sender, "estimates@acme.test")


class TopsideNameTests(EstimateBase):
    def test_the_stock_app_name_never_appears_on_customer_paperwork(self):
        b = BrandSettings.objects.get(pk=1)
        b.company_name = "Topside"
        b.save()
        r = self.page()
        self.assertNotContains(r, "Topside")
        doc = r.context["doc"]
        self.assertEqual(doc["company"], "")
        self.assertEqual(est_mod.default_subject(doc), "Your roof estimate")
        self.assertTrue(est_mod.default_message(doc).endswith("Thank you."))
        with override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test"):
            self.client.post(reverse("estimate_email", args=[self.est.pk]), {"to": "pat@example.com", "subject": "", "message": "Hi"})
            m = _mail.outbox[0]
            self.assertEqual(m.from_email, "crm@acme.test")
            self.assertNotIn("Topside", m.subject + m.body + m.alternatives[0].content)

    def test_the_old_name_counts_as_the_stock_name_too(self):
        self.assertTrue(branding.is_stock_name("Roofing CRM"))
        self.assertTrue(branding.is_stock_name("  topside ".title().strip()))
        self.assertTrue(branding.is_stock_name(""))
        self.assertFalse(branding.is_stock_name("Acme Roofing"))


class QuickLinkTests(VisitListBase):
    """Tap-to-call/text/email/Maps links and the clickable Jobs list."""

    def test_link_builders(self):
        from . import links
        self.assertEqual(links.tel("(501) 555-0142"), "tel:5015550142")
        self.assertEqual(links.tel("+1 501 555 0142"), "tel:+15015550142")
        self.assertEqual(links.sms("501-555-0142"), "sms:5015550142")
        self.assertEqual((links.tel("12"), links.tel(""), links.tel(None), links.sms("n/a")), ("", "", "", ""))
        self.assertEqual((links.mail("a@b.com"), links.mail("nope"), links.mail("")), ("mailto:a@b.com", "", ""))
        self.assertIn("query=12%20Oak%20St%2C%20Little%20Rock", links.maps("12 Oak St,  Little Rock"))
        self.assertEqual(links.maps(" "), "")
        self.assertEqual(str(links.phone_html("")), "")
        self.assertEqual(str(links.phone_html("call me")), "call me")        # no digits: plain text, no broken link
        self.assertIn("sms:5015550142", links.phone_html("501-555-0142"))
        for html in (links.phone_html("501-555-0142"), links.email_html("a@b.com"), links.maps_html("12 Oak St")):
            self.assertNotIn("&quot;", html)                    # the styling attributes are real attributes, not escaped text
            self.assertIn('class="text-primary-600', html)

    def test_jobs_list_links_job_and_customer(self):
        r = self.client.get(reverse("admin:core_job_changelist"))
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn(reverse("customer_page", args=[self.hayes.primary_contact_id]), html)
        self.assertIn(reverse("admin:core_job_change", args=[self.hayes.pk]), html)
        self.assertIn("tel:5015550142", html)
        self.assertEqual(html.count(f'href="{reverse("admin:core_job_change", args=[self.hayes.pk])}"') >= 2, True)   # number and address

    def test_jobs_list_sorts_by_customer(self):
        r = self.client.get(reverse("admin:core_job_changelist") + "?o=3")
        self.assertEqual(r.status_code, 200)

    def test_contacts_list_has_call_text_email(self):
        c = self.hayes.primary_contact
        c.email = "pat@example.com"
        c.save()
        html = self.client.get(reverse("admin:core_contact_changelist")).content.decode()
        for needle in ("tel:5015550142", "sms:5015550142", "mailto:pat@example.com"):
            self.assertIn(needle, html)

    def test_contacts_list_survives_blank_and_odd_values(self):
        Contact.objects.create(name="No Details")
        Contact.objects.create(name="Odd", phone="ext 5", email="not-an-email")
        r = self.client.get(reverse("admin:core_contact_changelist"))
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('href="mailto:not-an-email"', r.content.decode())

    def test_directory_and_customer_page_links(self):
        c = self.hayes.primary_contact
        c.email = "pat@example.com"
        c.save()
        d = self.client.get(reverse("customer_directory")).content.decode()
        for needle in ("tel:5015550142", "sms:5015550142", "mailto:pat@example.com", "google.com/maps/search"):
            self.assertIn(needle, d)
        p = self.client.get(reverse("customer_page", args=[c.pk])).content.decode()
        for needle in ("tel:5015550142", "sms:5015550142", "mailto:pat@example.com", "google.com/maps/search"):
            self.assertIn(needle, p)

    def test_visit_list_has_popup_hooks_and_links(self):
        v = self.visit(self.hayes, "install", 2, crew=self.crew_a)
        r = self.client.get(reverse("visit_list"))
        html = r.content.decode()
        self.assertIn(f'data-detail-url="{reverse("schedule_entry_detail", args=[0])}"', html)
        self.assertIn(f'class="vl-open" data-id="{v.pk}"', html)
        self.assertIn("tel:5015550142", html)
        self.assertIn("google.com/maps/search", html)
        # the pop-up reads the existing detail endpoint, which has what it shows
        d = self.client.get(reverse("schedule_entry_detail", args=[v.pk])).json()
        for key in ("phone", "address", "job_url", "customer_url", "edit_url", "when", "notes", "can_edit"):
            self.assertIn(key, d)


from . import attention as att  # noqa: E402
from . import search as gsearch  # noqa: E402
from .models import InsuranceClaim  # noqa: E402


class NeedsAttentionTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.crew = Crew.objects.create(name="Crew A")
        self.crew2 = Crew.objects.create(name="Crew B")
        self.hayes = self.job("scheduled", name="Hayes", address="1 Main")
        self.lee = self.job("scheduled", name="Lee", address="2 Elm")

    def visit(self, job, start_h, hours=4, **kw):
        s = self.now + timedelta(hours=start_h)
        return ScheduleEntry.objects.create(job=job, kind=kw.pop("kind", "install"), starts_at=s, ends_at=s + timedelta(hours=hours), **kw)

    def items(self, **flags):
        d = dash.build_dashboard("month", today=timezone.localdate())
        base = dict(schedule=True, pipeline=True, money=True, time_clock=True, now=self.now)
        base.update(flags)
        return {i["key"]: i for i in att.build_attention(d, **base)}

    def test_all_clear_when_nothing_is_wrong(self):
        self.visit(self.hayes, 24, assigned_crew=self.crew)
        self.assertEqual(self.items(), {})

    def test_unassigned_visit_is_flagged_but_deliveries_are_not(self):
        self.visit(self.hayes, 24)
        self.visit(self.lee, 30, kind="delivery")
        self.assertEqual(self.items()["unassigned"]["count"], 1)

    def test_double_booked_crew_and_person(self):
        self.visit(self.hayes, 24, assigned_crew=self.crew)
        self.visit(self.lee, 26, assigned_crew=self.crew)               # overlaps the first
        self.visit(self.lee, 60, assigned_crew=self.crew2)
        self.visit(self.hayes, 64, assigned_crew=self.crew2, status="cancelled")   # a cancelled visit never clashes
        item = self.items()["double_booked"]
        self.assertEqual(item["count"], 1)
        self.assertIn("Crew A", item["names"])
        emp = Employee.objects.create(name="Marcus", role="crew")
        a, b = self.visit(self.hayes, 100, assigned_crew=self.crew), self.visit(self.lee, 101, assigned_crew=self.crew2)
        a.employees.add(emp)
        b.employees.add(emp)
        self.assertEqual(self.items()["double_booked"]["count"], 2)

    def test_back_to_back_visits_are_not_double_booked(self):
        self.visit(self.hayes, 24, hours=4, assigned_crew=self.crew)
        self.visit(self.lee, 28, hours=4, assigned_crew=self.crew)
        self.assertNotIn("double_booked", self.items())

    def test_visits_that_passed_without_being_closed_out(self):
        old = self.visit(self.hayes, -30, assigned_crew=self.crew)
        self.visit(self.lee, -50, assigned_crew=self.crew, status="done")
        self.visit(self.lee, -24 * 40, assigned_crew=self.crew)         # ancient history is not nagged about
        self.assertEqual(self.items()["not_closed"]["count"], 1)
        old.status = "done"
        old.save()
        self.assertNotIn("not_closed", self.items())

    def test_old_unanswered_estimates_count_once_per_estimate_not_per_tier(self):
        for tier in ("good", "better"):
            Estimate.objects.create(job=self.hayes, version=1, tier=tier, status="sent", sent_at=self.now - timedelta(days=9))
        Estimate.objects.create(job=self.lee, version=1, status="sent", sent_at=self.now - timedelta(days=2))
        item = self.items()["estimates"]
        self.assertEqual((item["count"], item["names"]), (1, "Hayes"))

    def test_overdue_invoice_and_stale_jobs(self):
        self.invoice(self.hayes, 100000, due=timezone.localdate() - timedelta(days=3))
        self.invoice(self.lee, 100000, due=timezone.localdate() + timedelta(days=3))
        self.assertEqual(self.items()["overdue"]["count"], 1)

    def test_forgot_to_clock_out_and_hours_waiting(self):
        emp = Employee.objects.create(name="Dee", role="crew")
        entry = TimeEntry.objects.create(employee=emp, job=self.hayes, clock_in=self.now - timedelta(hours=20))
        item = self.items()["forgot_clock_out"]
        self.assertEqual((item["count"], item["names"]), (1, "Dee"))
        entry.clock_in = self.now - timedelta(hours=3)
        entry.save()
        self.assertNotIn("forgot_clock_out", self.items())
        emp2 = Employee.objects.create(name="Jo", role="crew")
        TimeEntry.objects.create(employee=emp2, job=self.hayes, clock_in=self.now - timedelta(hours=9), clock_out=self.now - timedelta(hours=1))
        self.assertEqual(self.items()["approve_hours"]["count"], 1)

    def test_groups_the_viewer_cannot_see_are_not_checked(self):
        self.visit(self.hayes, 24)
        self.invoice(self.hayes, 100000, due=timezone.localdate() - timedelta(days=3))
        self.assertEqual(sorted(self.items(schedule=False, time_clock=False, pipeline=False)), ["overdue"])
        self.assertEqual(sorted(self.items(money=False, time_clock=False, pipeline=False)), ["unassigned"])

    def test_dashboard_shows_the_card_and_its_links(self):
        self.visit(self.hayes, 24)
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn('id="db-need"', html)
        self.assertIn('data-need="unassigned"', html)
        self.assertIn("unassigned=1", html)

    def test_dashboard_says_all_clear(self):
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn("All clear", html)

    def test_every_link_on_the_card_opens(self):
        emp = Employee.objects.create(name="Dee", role="crew")
        TimeEntry.objects.create(employee=emp, job=self.hayes, clock_in=self.now - timedelta(hours=20))
        TimeEntry.objects.create(employee=Employee.objects.create(name="Jo", role="crew"), job=self.hayes, clock_in=self.now - timedelta(hours=9), clock_out=self.now - timedelta(hours=1))
        self.visit(self.hayes, 24)
        self.visit(self.hayes, -30, assigned_crew=self.crew)
        Estimate.objects.create(job=self.hayes, status="sent", sent_at=self.now - timedelta(days=9))
        self.invoice(self.hayes, 100000, due=timezone.localdate() - timedelta(days=3))
        import re
        html = self.client.get(reverse("dashboard")).content.decode()
        hrefs = re.findall(r'<a class="row [a-z]+" href="([^"]+)"', html)
        self.assertGreaterEqual(len(hrefs), 6)
        for h in hrefs:
            self.assertEqual(self.client.get(h).status_code, 200, h)

    def test_limited_user_only_sees_their_own_groups(self):
        self.visit(self.hayes, 24)
        self.limited_user("view_job", "view_contact")
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertNotIn('data-need="unassigned"', html)


class GlobalSearchTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.hayes = self.job("contracted", name="Pat Hayes", address="12 Oak St")
        self.hayes.primary_contact.phone = "(501) 555-0142"
        self.hayes.primary_contact.email = "pat@example.com"
        self.hayes.primary_contact.save()
        self.lee = self.job("scheduled", name="Dana Lee", address="9 Oak St")

    def titles(self, q, **kw):
        r = gsearch.search(q, **kw)
        return [x["title"] for x in r["customers"]], [x["title"] for x in r["jobs"]]

    def test_finds_by_name_phone_email_address_and_job_number(self):
        n = self.hayes.job_number
        for q in ("hayes", "555 0142", "5550142", "pat@example", "12 oak", n):
            c, j = self.titles(q)
            self.assertIn("Pat Hayes", c, q)
            self.assertTrue(any(t.startswith(n) for t in j), q)

    def test_every_word_must_match(self):
        self.assertEqual(self.titles("oak")[0], ["Dana Lee", "Pat Hayes"])
        self.assertEqual(self.titles("dana oak")[0], ["Dana Lee"])
        self.assertEqual(self.titles("dana elm"), ([], []))

    def test_short_or_blank_queries_return_nothing(self):
        for q in ("", " ", "a", None):
            self.assertEqual(self.titles(q), ([], []))

    def test_claim_number_finds_the_job(self):
        InsuranceClaim.objects.create(job=self.hayes, carrier="State Farm", claim_number="CLM-77881")
        c, j = self.titles("77881")
        self.assertEqual(c, ["Pat Hayes"])
        self.assertEqual(len(j), 1)

    def test_a_group_is_left_out_when_not_allowed(self):
        self.assertEqual(self.titles("hayes", customers=False)[0], [])
        self.assertEqual(self.titles("hayes", jobs=False)[1], [])

    def test_exact_job_number_ranks_first(self):
        c, j = self.titles(self.lee.job_number)
        self.assertTrue(j[0].startswith(self.lee.job_number))

    def test_palette_endpoint_returns_customers_and_jobs_with_links(self):
        r = self.client.get(reverse("admin:search") + "?s=hayes")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn(reverse("customer_page", args=[self.hayes.primary_contact_id]), html)
        self.assertIn(reverse("admin:core_job_change", args=[self.hayes.pk]), html)

    def test_palette_finds_a_customer_added_a_moment_ago(self):
        self.client.get(reverse("admin:search") + "?s=zed")
        self.job("lead", name="Zed Newperson", address="1 New St")
        self.assertIn("Zed Newperson", self.client.get(reverse("admin:search") + "?s=zed").content.decode())

    def test_palette_hides_what_the_user_may_not_see(self):
        u = get_user_model().objects.create_user("nojobs", password="pw", is_staff=True)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=["view_contact"]))
        self.client.force_login(u)
        html = self.client.get(reverse("admin:search") + "?s=hayes").content.decode()
        self.assertIn(reverse("customer_page", args=[self.hayes.primary_contact_id]), html)
        self.assertNotIn(reverse("admin:core_job_change", args=[self.hayes.pk]), html)
        u.user_permissions.clear()
        self.assertNotIn("Pat Hayes", self.client.get(reverse("admin:search") + "?s=hayes").content.decode())


class SearchMoreGroupsTests(GlobalSearchTests):
    """r89: estimates, invoices and notes are searchable too, and shown only to people who may see them."""
    def setUp(self):
        super().setUp()
        self.est = Estimate.objects.create(job=self.hayes, version=2)
        self.inv = Invoice.objects.create(job=self.hayes, kind="final", status="sent")
        self.note = Note.objects.create(job=self.hayes, author=self.boss, body="Gate code is 4471, dog in the back yard")
        self.all = dict(estimates=True, invoices=True, notes=True)

    def test_estimate_number_finds_it(self):
        n = f"{self.hayes.job_number}-2"
        r = gsearch.search(n, **self.all)
        self.assertEqual([x["id"] for x in r["estimates"]], [self.est.pk])

    def test_invoice_number_finds_it(self):
        r = gsearch.search(f"INV-{self.inv.pk:04d}", **self.all)
        self.assertEqual([x["id"] for x in r["invoices"]], [self.inv.pk])

    def test_note_text_finds_the_job_note_with_a_snippet(self):
        r = gsearch.search("gate code", **self.all)
        self.assertEqual(len(r["notes"]), 1)
        self.assertIn("4471", r["notes"][0]["title"])
        self.assertEqual(r["notes"][0]["job_id"], self.hayes.pk)

    def test_job_number_change_notes_are_not_listed_as_notes(self):
        Note.objects.create(job=self.hayes, author=self.boss, body="Job number changed from OLD-1 to NEW-2")
        self.assertEqual(gsearch.search("OLD-1", **self.all)["notes"], [])

    def test_groups_are_off_unless_asked_for(self):
        r = gsearch.search("hayes")
        self.assertEqual((r["estimates"], r["invoices"], r["notes"]), ([], [], []))

    def test_results_page_lists_every_group(self):
        html = self.client.get(reverse("search_page") + "?q=hayes").content.decode()
        for want in ("Customers", "Jobs", "Estimates", "Invoices", f"INV-{self.inv.pk:04d}"):
            self.assertIn(want, html)
        self.assertIn("Gate code", self.client.get(reverse("search_page") + "?q=gate").content.decode())

    def test_results_page_says_when_nothing_found(self):
        self.assertIn("sr-none", self.client.get(reverse("search_page") + "?q=zzzzqq").content.decode())

    def test_limited_login_does_not_see_money_or_notes(self):
        u = get_user_model().objects.create_user("lim", password="pw", is_staff=True)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=["view_contact", "view_job"]))
        self.client.force_login(u)
        html = self.client.get(reverse("search_page") + "?q=hayes").content.decode()
        self.assertNotIn(f"INV-{self.inv.pk:04d}", html)
        self.assertNotIn("Estimates (", html)
        self.assertNotIn("Gate code", self.client.get(reverse("search_page") + "?q=gate").content.decode())
        pal = self.client.get(reverse("admin:search") + "?s=hayes").content.decode()
        self.assertNotIn(reverse("admin:core_invoice_change", args=[self.inv.pk]), pal)

    def test_palette_has_see_all_link_and_new_groups(self):
        html = self.client.get(reverse("admin:search") + "?s=hayes").content.decode()
        self.assertIn(reverse("admin:core_invoice_change", args=[self.inv.pk]), html)
        self.assertIn(reverse("admin:core_estimate_change", args=[self.est.pk]), html)
        self.assertIn(reverse("search_page"), html)


# ---------------------------------------------------------------------------
# r26: time corrections
# ---------------------------------------------------------------------------
from unittest import mock  # noqa: E402

from . import corrections as corr  # noqa: E402
from . import followups as fu  # noqa: E402
from . import my_work as mw  # noqa: E402
from . import roles  # noqa: E402
from . import reminders as rem  # noqa: E402
from . import sms as smsmod  # noqa: E402
from .models import ReminderSent, TimeCorrection  # noqa: E402


def iso_local(dt):
    return timezone.localtime(dt).strftime("%Y-%m-%dT%H:%M")


class CorrectionBase(MyDayBase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.cin = self.now - timedelta(days=2, hours=9)
        self.cout = self.now - timedelta(days=2, hours=1)
        self.entry = TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=self.cin, clock_out=self.cout, break_minutes=30)

    def fix(self, **kw):
        a = dict(emp=self.al, entry_id=self.entry.pk, clock_in=iso_local(self.cin), clock_out=iso_local(self.cout + timedelta(hours=1)),
                 break_minutes=30, reason="Forgot to clock out", now=self.now)
        a.update(kw)
        return corr.request_fix(a.pop("emp"), a.pop("entry_id"), a.pop("clock_in"), a.pop("clock_out"), a.pop("break_minutes"), a.pop("reason"), now=a.pop("now"))


class CorrectionRequestTests(CorrectionBase):
    def test_fix_request_leaves_the_real_entry_alone(self):
        c = self.fix()
        self.assertEqual(c.status, "pending")
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.clock_out, self.cout.replace(second=self.entry.clock_out.second, microsecond=self.entry.clock_out.microsecond))
        self.assertEqual(c.old_clock_out, self.entry.clock_out)

    def test_cannot_fix_someone_elses_entry_or_an_open_one(self):
        with self.assertRaises(corr.CorrectionError):
            self.fix(emp=self.bo)
        open_ = TimeEntry.objects.create(employee=self.bo, job=self.job1, clock_in=self.now - timedelta(hours=2))
        with self.assertRaises(corr.CorrectionError) as cm:
            self.fix(emp=self.bo, entry_id=open_.pk)
        self.assertIn("Clock out first", str(cm.exception))

    def test_validation(self):
        bad = [
            dict(clock_out=iso_local(self.cin - timedelta(hours=1))),             # finish before start
            dict(clock_out=iso_local(self.now + timedelta(hours=3))),             # in the future
            dict(clock_out=iso_local(self.cin + timedelta(hours=25))),            # shift over 24 h
            dict(break_minutes=9999), dict(break_minutes=True), dict(break_minutes=-1),
            dict(reason="  "), dict(clock_in="nonsense"), dict(clock_in=""),
            dict(clock_out=iso_local(self.cout)),                                  # unchanged
        ]
        for kw in bad:
            with self.subTest(kw=kw), self.assertRaises(corr.CorrectionError):
                self.fix(**kw)
        self.assertEqual(TimeCorrection.objects.count(), 0)

    def test_break_longer_than_shift_and_too_old(self):
        with self.assertRaises(corr.CorrectionError):
            self.fix(clock_out=iso_local(self.cin + timedelta(minutes=20)), break_minutes=60)
        old = TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=self.now - timedelta(days=30, hours=8), clock_out=self.now - timedelta(days=30))
        with self.assertRaises(corr.CorrectionError):
            self.fix(entry_id=old.pk, clock_in=iso_local(old.clock_in), clock_out=iso_local(old.clock_out + timedelta(hours=1)))

    def test_overlap_with_another_entry_is_refused(self):
        TimeEntry.objects.create(employee=self.al, job=self.job2, clock_in=self.cout + timedelta(minutes=30), clock_out=self.cout + timedelta(hours=3))
        with self.assertRaises(corr.CorrectionError):
            self.fix()                                                           # new finish runs into it

    def test_one_waiting_request_per_entry_and_withdraw(self):
        c = self.fix()
        with self.assertRaises(corr.CorrectionError):
            self.fix(clock_out=iso_local(self.cout + timedelta(hours=2)))
        corr.withdraw(self.al, c.pk)
        with self.assertRaises(corr.CorrectionError):
            corr.withdraw(self.al, c.pk)                                         # already withdrawn
        self.fix(clock_out=iso_local(self.cout + timedelta(hours=2)))            # now allowed again
        with self.assertRaises(corr.CorrectionError):
            corr.withdraw(self.bo, c.pk)

    def test_add_a_missed_shift(self):
        a, b = self.now - timedelta(days=1, hours=9), self.now - timedelta(days=1, hours=1)
        c = corr.request_add(self.al, self.job2.pk, iso_local(a), iso_local(b), 30, "Phone died", now=self.now)
        self.assertIsNone(c.time_entry)
        self.assertEqual(TimeEntry.objects.filter(job=self.job2).count(), 0)
        with self.assertRaises(corr.CorrectionError):
            corr.request_add(self.al, self.job2.pk, iso_local(a), iso_local(b), 30, "Phone died", now=self.now)    # duplicate
        with self.assertRaises(corr.CorrectionError):
            corr.request_add(self.al, 99999, iso_local(a), iso_local(b), 30, "x", now=self.now)


class CorrectionDecisionTests(CorrectionBase):
    def test_approve_applies_times_and_approves_hours(self):
        c = self.fix()
        corr.decide(c.pk, self.boss, "approve", "ok", now=self.now)
        self.entry.refresh_from_db()
        self.assertEqual(iso_local(self.entry.clock_out), iso_local(self.cout + timedelta(hours=1)))
        self.assertIsNotNone(self.entry.approved_at)
        c.refresh_from_db()
        self.assertEqual((c.status, c.decided_by, c.decision_note), ("approved", self.boss, "ok"))
        with self.assertRaises(corr.CorrectionError):
            corr.decide(c.pk, self.boss, "deny", now=self.now)                   # already decided

    def test_deny_changes_nothing(self):
        c = self.fix()
        corr.decide(c.pk, self.boss, "deny", now=self.now)
        self.entry.refresh_from_db()
        self.assertEqual(iso_local(self.entry.clock_out), iso_local(self.cout))
        self.assertIsNone(self.entry.approved_at)

    def test_approving_a_missed_shift_creates_an_approved_manual_entry(self):
        a, b = self.now - timedelta(days=1, hours=9), self.now - timedelta(days=1, hours=1)
        c = corr.request_add(self.al, self.job2.pk, iso_local(a), iso_local(b), 0, "Phone died", now=self.now)
        corr.decide(c.pk, self.boss, "approve", now=self.now)
        e = TimeEntry.objects.get(job=self.job2)
        self.assertEqual((e.employee, e.source), (self.al, "manual"))
        self.assertIsNotNone(e.approved_at)
        self.assertEqual(e.hourly_rate_cents, 2500)

    def test_approval_rechecks_overlap_and_open_entry(self):
        c = self.fix()
        TimeEntry.objects.create(employee=self.al, job=self.job2, clock_in=self.cout + timedelta(minutes=30), clock_out=self.cout + timedelta(hours=3))
        with self.assertRaises(corr.CorrectionError):
            corr.decide(c.pk, self.boss, "approve", now=self.now)
        c.refresh_from_db()
        self.assertEqual(c.status, "pending")

    def test_bad_decision_word(self):
        c = self.fix()
        with self.assertRaises(corr.CorrectionError):
            corr.decide(c.pk, self.boss, "maybe")


class CorrectionPageTests(CorrectionBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.al_user)

    def test_my_day_endpoint_fix_add_withdraw(self):
        r = self.post("myday_correction", {"action": "fix", "entry": self.entry.pk, "clock_in": iso_local(self.cin),
                                           "clock_out": iso_local(self.cout + timedelta(hours=1)), "break_minutes": 30, "reason": "late out"}).json()
        self.assertTrue(r["ok"], r)
        r2 = self.post("myday_correction", {"action": "withdraw", "id": r["id"]}).json()
        self.assertTrue(r2["ok"])
        self.assertFalse(self.post("myday_correction", {"action": "fix", "entry": self.entry.pk}).json()["ok"])
        self.assertFalse(self.post("myday_correction", {"action": "zap"}).json()["ok"])
        self.assertEqual(self.client.get(reverse("myday_correction")).status_code, 405)

    def test_my_day_shows_panel_with_fixable_entries(self):
        html = self.client.get(reverse("myday")).content.decode()
        self.assertIn("data-correction-url", html)
        self.assertIn(iso_local(self.cout), html)

    def test_unlinked_login_cannot_post(self):
        u = get_user_model().objects.create_user("nolink", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.post("myday_correction", {"action": "withdraw", "id": 1}).status_code, 403)

    def test_office_page_permissions_and_decide(self):
        c = self.fix()
        self.assertEqual(self.client.get(reverse("time_corrections")).status_code, 403)     # crew can't see it
        self.assertEqual(self.post("time_correction_decide", {"id": c.pk, "decision": "approve"}).status_code, 403)
        self.client.force_login(self.boss)
        html = self.client.get(reverse("time_corrections")).content.decode()
        self.assertIn("Al Laborer", html)
        self.assertIn("Forgot to clock out", html)
        r = self.post("time_correction_decide", {"id": c.pk, "decision": "approve"}).json()
        self.assertTrue(r["ok"])
        self.assertFalse(self.post("time_correction_decide", {"id": c.pk, "decision": "approve"}).json()["ok"])
        self.assertIn("Already decided", self.client.get(reverse("time_corrections")).content.decode())

    def test_script_in_reason_is_escaped(self):
        self.fix(reason="<script>alert(1)</script>")
        self.client.force_login(self.boss)
        html = self.client.get(reverse("time_corrections")).content.decode()
        self.assertNotIn("<script>alert(1)", html)

    def test_needs_attention_item_only_for_approvers(self):
        self.fix()
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("admin:index")), "time corrections" if False else reverse("time_corrections"))
        d = dash.build_dashboard("month", today=timezone.localdate())
        base = dict(schedule=False, pipeline=False, money=False, time_clock=False, now=self.now)
        keys = {i["key"] for i in att.build_attention(d, corrections=True, **base)}
        self.assertIn("time_corrections", keys)
        keys = {i["key"] for i in att.build_attention(d, corrections=False, **base)}
        self.assertNotIn("time_corrections", keys)


# ---------------------------------------------------------------------------
# r26: appointment reminder texts
# ---------------------------------------------------------------------------
class SmsTests(TestCase):
    def test_normalize(self):
        n = smsmod.normalize
        self.assertEqual(n("(501) 555-0123"), "+15015550123")
        self.assertEqual(n("1-501-555-0123"), "+15015550123")
        self.assertEqual(n("+44 20 7946 0958"), "+442079460958")
        for bad in ("", None, "555-0123", "12345", "+12"):
            self.assertEqual(n(bad), "")

    def test_not_configured_never_calls_out(self):
        with mock.patch.dict("os.environ", {}, clear=True), mock.patch.object(smsmod, "_post") as post:
            self.assertFalse(smsmod.configured())
            with self.assertRaises(smsmod.SmsError):
                smsmod.send("5015550123", "hi")
            post.assert_not_called()

    def test_sends_with_from_or_messaging_service(self):
        env = {"TWILIO_ACCOUNT_SID": "ACx", "TWILIO_AUTH_TOKEN": "t", "TWILIO_FROM": "+15005550006"}
        with mock.patch.dict("os.environ", env), mock.patch.object(smsmod, "_post", return_value={"sid": "SM1"}) as post:
            self.assertEqual(smsmod.send("5015550123", "hi"), "SM1")
            self.assertEqual(post.call_args[0][1], {"To": "+15015550123", "Body": "hi", "From": "+15005550006"})
        with mock.patch.dict("os.environ", {**env, "TWILIO_FROM": "MG123"}), mock.patch.object(smsmod, "_post", return_value={}) as post:
            smsmod.send("5015550123", "hi")
            self.assertEqual(post.call_args[0][1]["MessagingServiceSid"], "MG123")
        with mock.patch.dict("os.environ", env), self.assertRaises(smsmod.SmsError):
            smsmod.send("123", "hi")


TWILIO_ENV = {"TWILIO_ACCOUNT_SID": "ACx", "TWILIO_AUTH_TOKEN": "t", "TWILIO_FROM": "+15005550006"}


class ReminderBase(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.get(username="boss"))
        self.crew = Crew.objects.create(name="Crew A")
        self.local_now = timezone.localtime().replace(hour=17, minute=0, second=0, microsecond=0)
        self.now = self.local_now
        self.hayes = self.job("scheduled", name="Pat Hayes", address="12 Oak St")
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(phone="(501) 555-0123")
        self.env = mock.patch.dict("os.environ", TWILIO_ENV)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.fake = mock.patch.object(smsmod, "_post", return_value={"sid": "SMabc"})
        self.post = self.fake.start()
        self.addCleanup(self.fake.stop)

    def visit(self, job=None, hours_from_now=15, kind="install", **kw):
        s = self.now + timedelta(hours=hours_from_now)
        return ScheduleEntry.objects.create(job=job or self.hayes, kind=kind, starts_at=s, ends_at=s + timedelta(hours=4), assigned_crew=self.crew, **kw)

    def brand(self, **kw):
        b = BrandSettings.objects.filter(pk=1).first() or BrandSettings()
        for k, v in kw.items():
            setattr(b, k, v)
        b.save()
        return b


class ReminderMessageTests(ReminderBase):
    def test_default_message_fills_every_blank(self):
        self.brand(company_name="Summit Roofing")
        v = self.visit()
        text = rem.render_message(v)
        self.assertIn("Hi Pat,", text)
        self.assertIn("Summit Roofing", text)
        self.assertIn("install", text)
        self.assertIn("12 Oak St, Little Rock", text)
        self.assertIn("STOP", text)
        self.assertNotIn("{", text)

    def test_company_name_ending_in_a_period_does_not_double_it(self):
        self.brand(company_name="Summit Roofing Co.")
        self.assertIn("this is Summit Roofing Co. A reminder", rem.render_message(self.visit()))

    def test_broken_template_falls_back_and_form_rejects_it(self):
        v = self.visit()
        BrandSettings.objects.filter(pk=1).update(reminder_message="Hi {nope}") if BrandSettings.objects.filter(pk=1).exists() else None
        b = self.brand()
        BrandSettings.objects.filter(pk=1).update(reminder_message="Hi {first_name} {")
        self.assertIn("Hi Pat", rem.render_message(v, BrandSettings.objects.get(pk=1)))
        from django.core.exceptions import ValidationError
        for bad in ("Hi {nope}", "Hi {", "{0}"):
            b.reminder_message = bad
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                b.clean()
        b.reminder_message = "Hi {first_name}, see you {day} at {time}."
        b.clean()


class ReminderSendTests(ReminderBase):
    def test_send_one_logs_everything_and_never_doubles(self):
        v = self.visit()
        row = rem.send_one(v.pk, manual=True, now=self.now)
        self.assertEqual((row.status, row.provider_id, row.to_number), ("sent", "SMabc", "+15015550123"))
        c = Communication.objects.get(job=self.hayes)
        self.assertEqual((c.channel, c.direction), ("sms", "out"))
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(v.pk, now=self.now)
        self.assertEqual(self.post.call_count, 1)
        v.starts_at += timedelta(hours=1)
        v.ends_at += timedelta(hours=1)
        v.save()
        rem.send_one(v.pk, now=self.now)                                         # moved: reminded again
        self.assertEqual(self.post.call_count, 2)

    def test_refuses_opted_out_past_cancelled_and_numberless(self):
        v = self.visit()
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(sms_opt_out=True)
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(v.pk, now=self.now)
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(sms_opt_out=False, phone="")
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(v.pk, now=self.now)
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(phone="5015550123")
        ScheduleEntry.objects.filter(pk=v.pk).update(status="cancelled")
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(v.pk, now=self.now)
        past = self.visit(hours_from_now=-3)
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(past.pk, now=self.now)
        self.assertEqual(self.post.call_count, 0)

    def test_twilio_stop_reply_marks_customer_do_not_text(self):
        v = self.visit()
        self.post.side_effect = smsmod.SmsError("unsubscribed", smsmod.OPTED_OUT_CODE)
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(v.pk, now=self.now)
        self.assertTrue(Contact.objects.get(pk=self.hayes.primary_contact_id).sms_opt_out)
        self.assertEqual(ReminderSent.objects.get().status, "failed")
        self.assertEqual(Communication.objects.count(), 0)

    def test_failure_is_recorded_without_blocking_retry(self):
        v = self.visit()
        self.post.side_effect = smsmod.SmsError("boom")
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(v.pk, now=self.now)
        self.post.side_effect = None
        rem.send_one(v.pk, now=self.now)
        self.assertEqual(sorted(ReminderSent.objects.values_list("status", flat=True)), ["failed", "sent"])


class ReminderPlanTests(ReminderBase):
    def test_plan_rows(self):
        a = self.visit()
        self.visit(kind="delivery")
        self.visit(status="cancelled")
        self.visit(hours_from_now=80)                                            # beyond two days
        other = self.job("scheduled", name="No Phone", address="1 A St")
        self.visit(job=other)
        sms_off = self.job("scheduled", name="Never Text", address="2 B St")
        Contact.objects.filter(pk=sms_off.primary_contact_id).update(phone="5015550199", sms_opt_out=True)
        self.visit(job=sms_off)
        caller = self.job("scheduled", name="Phone Person", address="3 C St")
        Contact.objects.filter(pk=caller.primary_contact_id).update(phone="5015550188", preferred_contact="call")
        self.visit(job=caller)
        rows = {r["contact"].name: r for r in rem.plan(self.now, days=1)}
        self.assertEqual(set(rows), {"Pat Hayes", "No Phone", "Never Text", "Phone Person"})
        self.assertEqual((rows["Pat Hayes"]["state"], rows["Pat Hayes"]["auto"]), ("ready", True))
        self.assertEqual(rows["No Phone"]["state"], "skip")
        self.assertEqual(rows["Never Text"]["state"], "skip")
        self.assertEqual((rows["Phone Person"]["state"], rows["Phone Person"]["auto"]), ("ready", False))
        rem.send_one(a.pk, now=self.now)
        self.assertEqual({r["contact"].name: r for r in rem.plan(self.now, days=1)}["Pat Hayes"]["state"], "sent")


class ReminderAutoTests(ReminderBase):
    def tomorrow_visit(self, **kw):
        local = timezone.localtime(self.now)
        s = timezone.make_aware(datetime.combine(local.date() + timedelta(days=1), time(8, 0)))
        return ScheduleEntry.objects.create(job=kw.pop("job", self.hayes), kind="install", starts_at=s, ends_at=s + timedelta(hours=8), assigned_crew=self.crew, **kw)

    def test_off_by_default_and_too_early_and_unconfigured(self):
        self.tomorrow_visit()
        self.assertIn("off", rem.run_auto(self.now)["note"])
        self.brand(reminders_on=True, reminder_send_hour=16)
        early = self.now.replace(hour=9)
        self.assertIn("early", rem.run_auto(early)["note"])
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertIn("not set up", rem.run_auto(self.now)["note"])
        self.assertEqual(self.post.call_count, 0)

    def test_sends_tomorrows_once_only(self):
        v = self.tomorrow_visit()
        later = self.job("scheduled", name="Later", address="9 Z St")
        Contact.objects.filter(pk=later.primary_contact_id).update(phone="5015550177")
        s = v.starts_at + timedelta(days=1)
        ScheduleEntry.objects.create(job=later, kind="install", starts_at=s, ends_at=s + timedelta(hours=4), assigned_crew=self.crew)
        self.brand(reminders_on=True, reminder_send_hour=16)
        r = rem.run_auto(self.now)
        self.assertEqual((r["sent"], r["failed"]), (1, 0))
        self.assertEqual(self.post.call_count, 1)
        rem.run_auto(self.now)
        rem.run_auto(self.now + timedelta(hours=1))
        self.assertEqual(self.post.call_count, 1)

    def test_failures_retry_up_to_three_times(self):
        self.tomorrow_visit()
        self.brand(reminders_on=True, reminder_send_hour=16)
        self.post.side_effect = smsmod.SmsError("down")
        for _ in range(5):
            rem.run_auto(self.now)
        self.assertEqual(self.post.call_count, rem.MAX_TRIES)

    def test_management_command_runs(self):
        from io import StringIO

        from django.core.management import call_command
        out = StringIO()
        call_command("send_reminders", stdout=out)
        self.assertIn("Reminders:", out.getvalue())


class ReminderPageTests(ReminderBase):
    def test_page_lists_visits_and_send_button_works(self):
        v = self.visit()
        html = self.client.get(reverse("reminders")).content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertIn("data-send", html)
        r = self.client.post(reverse("reminder_send"), '{"entry": %d}' % v.pk, content_type="application/json").json()
        self.assertTrue(r["ok"], r)
        self.assertIn("Sent", self.client.get(reverse("reminders")).content.decode())
        r = self.client.post(reverse("reminder_send"), '{"entry": %d}' % v.pk, content_type="application/json").json()
        self.assertFalse(r["ok"])
        self.assertFalse(self.client.post(reverse("reminder_send"), '{"entry": "x"}', content_type="application/json").json()["ok"])
        self.assertEqual(self.client.post(reverse("reminder_send"), '{"entry": 99999}', content_type="application/json").status_code, 404)
        self.assertEqual(self.client.get(reverse("reminder_send")).status_code, 405)

    def test_buttons_off_when_not_configured(self):
        self.visit()
        with mock.patch.dict("os.environ", {}, clear=True):
            html = self.client.get(reverse("reminders")).content.decode()
        self.assertIn("isn&#x27;t set up yet", html.replace("isn't", "isn&#x27;t")) if "isn't" in html else self.assertIn("set up yet", html)
        self.assertIn("disabled", html)

    def test_permissions(self):
        u = get_user_model().objects.create_user("nobody", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("reminders")).status_code, 403)
        self.assertEqual(self.client.post(reverse("reminder_send"), '{"entry": 1}', content_type="application/json").status_code, 403)

    def test_customer_name_is_escaped(self):
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(name="<b>Bold</b> Pat")
        self.visit()
        self.assertNotIn("<b>Bold</b>", self.client.get(reverse("reminders")).content.decode())

    def test_branding_form_has_reminder_fields(self):
        html = self.client.get(reverse("admin:core_brandsettings_change", args=[self.brand().pk])).content.decode()
        for name in ("reminders_on", "reminder_send_hour", "reminder_message"):
            self.assertIn(f'name="{name}"', html)


# ---------------------------------------------------------------------------
# r27: unpaid invoices, printable invoices, crew day sheet
# ---------------------------------------------------------------------------
from . import day_sheet as dsheet  # noqa: E402
from . import invoices as invmod  # noqa: E402
from . import receivables as recv  # noqa: E402


class UnpaidInvoiceTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.hayes = self.job("scheduled", name="Pat Hayes", address="1 Main")
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(phone="(501) 555-0123", email="pat@example.com")
        self.lee = self.job("scheduled", name="Lee Smith", address="2 Elm")

    def test_buckets_sorting_and_what_is_left_out(self):
        late10 = self.invoice(self.hayes, 100000, due=self.today - timedelta(days=10))
        late45 = self.invoice(self.lee, 250000, due=self.today - timedelta(days=45))
        soon = self.invoice(self.hayes, 50000, due=self.today + timedelta(days=3))
        today_due = self.invoice(self.hayes, 40000, due=self.today)
        later = self.invoice(self.hayes, 70000, due=self.today + timedelta(days=30))     # not a worry yet
        nodate = self.invoice(self.lee, 30000, due=None)
        self.invoice(self.hayes, 99900, status="draft", due=self.today - timedelta(days=5))
        self.invoice(self.hayes, 88800, status="void", due=self.today - timedelta(days=5))
        self.invoice(self.hayes, 77700, due=self.today - timedelta(days=5), paid=77700)  # paid in full
        r = recv.build(self.today)
        self.assertEqual([x["id"] for x in r["overdue"]], [late45.pk, late10.pk])         # most late first
        self.assertEqual([x["id"] for x in r["upcoming"]], [today_due.pk, soon.pk])
        self.assertEqual([x["id"] for x in r["undated"]], [nodate.pk])
        self.assertEqual(r["overdue_total"], "$3,500.00")
        self.assertEqual({a["label"]: a["count"] for a in r["aging"]}, {"1-30 days late": 1, "31-60 days late": 1, "61-90 days late": 0, "Over 90 days late": 0})
        self.assertEqual(r["owed_total"], "$5,400.00")                                    # every sent invoice with a balance (drafts, void, paid left out)
        self.assertNotIn(later.pk, [x["id"] for x in r["overdue"] + r["upcoming"] + r["undated"]])
        self.assertEqual(recv.build(self.today, show="overdue")["upcoming"], [])

    def test_partial_payment_uses_balance(self):
        self.invoice(self.hayes, 100000, due=self.today - timedelta(days=3), paid=40000)
        row = recv.build(self.today)["overdue"][0]
        self.assertEqual((row["balance"], row["total"], row["partly_paid"]), ("$600.00", "$1,000.00", True))
        self.assertTrue(row["last_payment"])

    def test_reminder_links(self):
        self.invoice(self.hayes, 100000, due=self.today - timedelta(days=3))
        row = recv.build(self.today)["overdue"][0]
        self.assertTrue(row["text_link"].startswith("sms:5015550123?&body=Hi%20Pat"))
        self.assertTrue(row["mail_link"].startswith("mailto:pat@example.com?subject="))
        self.assertIn("$1,000.00", row["message"])
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(sms_opt_out=True, email="")
        row = recv.build(self.today)["overdue"][0]
        self.assertEqual((row["text_link"], row["mail_link"]), ("", ""))

    def test_page_dashboard_link_and_permissions(self):
        self.invoice(self.hayes, 100000, due=self.today - timedelta(days=3))
        html = self.client.get(reverse("unpaid_invoices")).content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertIn("3 days late", html)
        self.assertIn("Text reminder", html)
        self.assertIn(reverse("unpaid_invoices"), self.client.get(reverse("admin:index")).content.decode())
        u = self.limited_user("view_contact")
        self.assertEqual(self.client.get(reverse("unpaid_invoices")).status_code, 403)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename="view_invoice"))
        self.client.force_login(get_user_model().objects.get(pk=u.pk))
        self.assertEqual(self.client.get(reverse("unpaid_invoices") + "?show=overdue").status_code, 200)

    def test_customer_name_is_escaped_on_page(self):
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(name="<i>X</i> Pat")
        self.invoice(self.hayes, 100000, due=self.today - timedelta(days=3))
        self.assertNotIn("<i>X</i>", self.client.get(reverse("unpaid_invoices")).content.decode())

    def test_empty_state(self):
        self.assertIn("Nothing is past due", self.client.get(reverse("unpaid_invoices")).content.decode())


class InvoicePrintTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.hayes = self.job("scheduled", name="Pat Hayes", address="1 Main")

    def test_document_numbers_and_money(self):
        inv = self.invoice(self.hayes, 100000, due=self.today + timedelta(days=5), paid=25000)
        Invoice.objects.filter(pk=inv.pk).update(tax_rate="0.1")
        doc = invmod.build(inv, today=self.today)
        self.assertEqual((doc["subtotal"], doc["tax"], doc["total"], doc["paid"], doc["balance"]), ("$1,000.00", "$100.00", "$1,100.00", "$250.00", "$850.00"))
        self.assertEqual((doc["state"], doc["number"]), ("due", f"INV-{inv.pk:04d}"))
        self.assertEqual(len(doc["payments"]), 1)

    def test_states(self):
        paid = self.invoice(self.hayes, 1000, paid=1000)
        late = self.invoice(self.hayes, 1000, due=self.today - timedelta(days=1))
        draft = self.invoice(self.hayes, 1000, status="draft")
        void = self.invoice(self.hayes, 1000, status="void")
        self.assertEqual([invmod.state(i, self.today) for i in (paid, late, draft, void)], ["paid", "overdue", "draft", "void"])

    def test_page_renders_stamp_and_never_shows_cost(self):
        BrandSettings.objects.update_or_create(pk=1, defaults={"company_name": "Summit Roofing", "invoice_terms": "Make checks payable to Summit Roofing."})
        inv = self.invoice(self.hayes, 100000, due=self.today - timedelta(days=2))
        html = self.client.get(reverse("invoice_print", args=[inv.pk])).content.decode()
        for text in ("INVOICE", "Pat Hayes", "$1,000.00", "Make checks payable", "Past due since", "Summit Roofing"):
            self.assertIn(text, html)
        paid = self.invoice(self.hayes, 5000, paid=5000)
        self.assertIn('class="stamp PAID"', self.client.get(reverse("invoice_print", args=[paid.pk])).content.decode())
        draft = self.invoice(self.hayes, 5000, status="draft")
        self.assertIn('class="stamp DRAFT"', self.client.get(reverse("invoice_print", args=[draft.pk])).content.decode())

    def test_permissions_and_missing(self):
        inv = self.invoice(self.hayes, 1000)
        self.assertEqual(self.client.get(reverse("invoice_print", args=[99999])).status_code, 404)
        u = self.limited_user("view_contact")
        self.assertEqual(self.client.get(reverse("invoice_print", args=[inv.pk])).status_code, 403)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename="view_invoice"))
        self.client.force_login(get_user_model().objects.get(pk=u.pk))
        self.assertEqual(self.client.get(reverse("invoice_print", args=[inv.pk])).status_code, 200)

    def test_description_is_escaped(self):
        inv = self.invoice(self.hayes, 1000)
        InvoiceLine.objects.filter(invoice=inv).update(description="<script>x</script>")
        self.assertNotIn("<script>x", self.client.get(reverse("invoice_print", args=[inv.pk])).content.decode())

    def test_admin_shows_print_link(self):
        inv = self.invoice(self.hayes, 1000)
        self.assertIn(reverse("invoice_print", args=[inv.pk]), self.client.get(reverse("admin:core_invoice_change", args=[inv.pk])).content.decode())
        self.assertIn(reverse("invoice_print", args=[inv.pk]), self.client.get(reverse("admin:core_invoice_changelist")).content.decode())

    def test_branding_form_has_invoice_terms(self):
        html = self.client.get(reverse("admin:core_brandsettings_change", args=[BrandSettings.objects.get_or_create(pk=1)[0].pk])).content.decode()
        self.assertIn('name="invoice_terms"', html)


class DaySheetTests(MyDayBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.day = timezone.localdate() + timedelta(days=1)
        Property.objects.filter(pk=self.job1.site_id).update(notes="Gate code 4471")
        Contact.objects.filter(pk=self.job1.primary_contact_id).update(phone="(501) 555-0123")

    def at_day(self, hour):
        return timezone.make_aware(datetime.combine(self.day, time(hour, 0)))

    def entry(self, job=None, h=8, hours=4, **kw):
        kw.setdefault("assigned_crew", self.crew)
        named = kw.pop("named", None)
        e = ScheduleEntry.objects.create(job=job or self.job1, kind=kw.pop("kind", "install"), starts_at=self.at_day(h), ends_at=self.at_day(h) + timedelta(hours=hours), **kw)
        if named:
            e.employees.set(named)
        return e

    def test_groups_people_and_ordering(self):
        self.entry(h=13, job=self.job2)
        self.entry(h=8)
        self.entry(h=9, assigned_crew=self.other_crew, job=self.job2)
        sub = Subcontractor.objects.create(company="Gutter Guys", contact_name="Gus", phone="501-555-0199")
        self.entry(h=10, assigned_crew=None, assigned_subcontractor=sub)
        self.entry(h=11, assigned_crew=None)
        sheet = dsheet.build(self.day)
        self.assertEqual([g["title"] for g in sheet["groups"]], ["Crew A", "Crew B", "Gutter Guys", "Not assigned to anyone yet"])
        a = sheet["groups"][0]
        self.assertEqual([v["time"] for v in a["visits"]], ["8:00 AM - 12:00 PM", "1:00 PM - 5:00 PM"])
        self.assertEqual({p["name"] for p in a["people"]}, {"Lee Lead", "Al Laborer", "Bo Laborer"})
        self.assertEqual(sheet["groups"][2]["people"][0]["name"], "Gus")
        self.assertEqual(sheet["visit_count"], 5)

    def test_cancelled_and_other_days_left_out_rained_out_flagged(self):
        self.entry(status="cancelled")
        self.entry(h=9, status="rained_out", job=self.job2)
        far = ScheduleEntry.objects.create(job=self.job1, kind="install", starts_at=self.at_day(8) + timedelta(days=3), ends_at=self.at_day(12) + timedelta(days=3), assigned_crew=self.crew)
        sheet = dsheet.build(self.day)
        self.assertEqual(sheet["visit_count"], 1)
        self.assertTrue(sheet["groups"][0]["visits"][0]["flag"])
        self.assertNotIn(far.pk, [v["id"] for g in sheet["groups"] for v in g["visits"]])

    def test_visit_details_and_named_people(self):
        self.entry(notes="Dog in the back yard", named=[self.al])
        v = dsheet.build(self.day)["groups"][0]["visits"][0]
        self.assertEqual((v["customer"], v["site_notes"], v["visit_notes"], v["named"]), ("Hayes", "Gate code 4471", "Dog in the back yard", ["Al Laborer"]))
        self.assertEqual({p["name"] for p in dsheet.build(self.day)["groups"][0]["people"]}, {"Al Laborer"})

    def test_page_shows_notes_never_money_and_date_navigation(self):
        self.entry(notes="Dog in the back yard")
        Job.objects.filter(pk=self.job1.pk).update(contract_total_cents=1234500)
        html = self.client.get(reverse("day_sheet") + f"?date={self.day}").content.decode()
        for text in ("Crew A", "Gate code 4471", "Dog in the back yard", "Print all sheets", "Day before"):
            self.assertIn(text, html)
        self.assertNotIn("12,345", html)
        self.assertIn("No visits on the schedule", self.client.get(reverse("day_sheet") + f"?date={self.day + timedelta(days=30)}").content.decode())
        self.assertEqual(self.client.get(reverse("day_sheet") + "?date=garbage").status_code, 200)

    def test_notes_are_escaped_and_permissions(self):
        self.entry(notes="<script>x</script>")
        self.assertNotIn("<script>x", self.client.get(reverse("day_sheet") + f"?date={self.day}").content.decode())
        nobody = get_user_model().objects.create_user("nobody", password="pw", is_staff=True)
        self.client.force_login(nobody)
        self.assertEqual(self.client.get(reverse("day_sheet")).status_code, 403)
        nobody.user_permissions.set(Permission.objects.filter(codename="view_scheduleentry"))
        self.client.force_login(get_user_model().objects.get(pk=nobody.pk))
        self.assertEqual(self.client.get(reverse("day_sheet")).status_code, 200)


# ---------------------------------------------------------------------------
# r28: job heads-up note, saved filters
# ---------------------------------------------------------------------------
from . import saved_filters as sfmod  # noqa: E402
from .models import SavedFilter  # noqa: E402


class HeadsUpTests(MyDayBase):
    def setUp(self):
        super().setUp()
        Job.objects.filter(pk=self.job1.pk).update(heads_up="Call before arriving - dog")
        self.job1.refresh_from_db()
        self.v = self.visit(days=1)

    def test_schedule_and_pipeline_detail_and_tooltip(self):
        self.client.force_login(self.boss)
        d = self.client.get(reverse("schedule_entry_detail", args=[self.v.pk])).json()
        self.assertEqual(d["heads_up"], "Call before arriving - dog")
        p = self.client.get(reverse("pipeline_job_detail", args=[self.job1.pk])).json()
        self.assertEqual(p["heads_up"], "Call before arriving - dog")
        e = ScheduleEntry.objects.select_related("job__site").get(pk=self.v.pk)
        quiet = self.visit(job=self.job2, days=1)
        self.assertEqual(self.job2.heads_up, "")
        self.assertEqual(ScheduleEntry.objects.get(pk=quiet.pk).job.heads_up, "")

    def test_my_day_day_sheet_visit_list_customer_page_and_job_list_show_it(self):
        self.visit(days=0)
        self.client.force_login(self.al_user)
        self.assertIn("Call before arriving - dog", self.client.get(reverse("myday")).content.decode())
        self.assertEqual(myday.build_my_day(self.al).upcoming[0]["visits"][0]["heads_up"], "Call before arriving - dog")
        self.client.force_login(self.boss)
        day = timezone.localtime(self.v.starts_at).date()
        self.assertEqual(dsheet.build(day)["groups"][0]["visits"][0]["heads_up"], "Call before arriving - dog")
        self.assertIn("Call before arriving", self.client.get(reverse("day_sheet") + f"?date={day}").content.decode())
        self.assertIn("Call before arriving", self.client.get(reverse("visit_list")).content.decode())
        self.assertIn("Call before arriving", self.client.get(reverse("customer_page", args=[self.job1.primary_contact_id])).content.decode())
        self.assertIn("Call before arriving", self.client.get(reverse("admin:core_job_changelist")).content.decode())

    def test_job_form_has_the_field_first_and_it_is_escaped(self):
        self.client.force_login(self.boss)
        Job.objects.filter(pk=self.job1.pk).update(heads_up="<script>x</script>")
        html = self.client.get(reverse("admin:core_job_change", args=[self.job1.pk]) + "?edit=1").content.decode()
        self.assertIn('name="heads_up"', html)
        self.assertNotIn("<script>x</script>", self.client.get(reverse("visit_list")).content.decode())
        self.assertNotIn("<script>x</script>", self.client.get(reverse("admin:core_job_changelist")).content.decode())


class SavedFilterLogicTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.path = reverse("admin:core_job_changelist")
        self.other = get_user_model().objects.create_user("other", password="pw", is_staff=True)

    def test_clean_query(self):
        self.assertEqual(sfmod.clean_query("?stage__id__exact=3&p=2&page=4&q=roof+leak&csrfmiddlewaretoken=x&empty="), "stage__id__exact=3&q=roof+leak")
        for bad in ("", "?p=2", "?page=1&_popup=1", None, 5):
            with self.assertRaises(sfmod.SavedFilterError):
                sfmod.clean_query(bad)
        with self.assertRaises(sfmod.SavedFilterError):
            sfmod.clean_query("q=" + "a" * 1100)

    def test_save_validates_page_and_name_and_overwrites_same_name(self):
        f, created = sfmod.save(self.boss, self.path, "  Insurance   jobs ", "job_type=insurance")
        self.assertEqual((f.name, created), ("Insurance jobs", True))
        f2, created2 = sfmod.save(self.boss, self.path, "insurance jobs", "job_type=insurance&stage__id__exact=2", shared=True)
        self.assertEqual((f2.pk, created2, f2.shared), (f.pk, False, True))
        self.assertEqual(SavedFilter.objects.count(), 1)
        for args in ((self.path, "", "a=1"), (self.path, "x" * 61, "a=1"), ("/admin/auth/user/", "ok", "a=1"), ("https://evil.example/", "ok", "a=1"), (self.path, "ok", "")):
            with self.subTest(args=args), self.assertRaises(sfmod.SavedFilterError):
                sfmod.save(self.boss, *args)

    def test_private_vs_shared_listing_and_delete_rights(self):
        mine = sfmod.save(self.boss, self.path, "Mine", "a=1")[0]
        shared = sfmod.save(self.boss, self.path, "Team view", "a=2", shared=True)[0]
        names = lambda u: [x["name"] for x in sfmod.listing(u, self.path)]      # noqa: E731
        self.assertEqual(names(self.boss), ["Mine", "Team view"])
        self.assertEqual(names(self.other), ["Team view"])                        # private ones stay private
        with self.assertRaises(sfmod.SavedFilterError):
            sfmod.delete(self.other, shared.pk)                                   # not theirs
        self.assertFalse(sfmod.listing(self.other, self.path)[0]["can_delete"])
        sfmod.delete(self.boss, mine.pk)
        with self.assertRaises(sfmod.SavedFilterError):
            sfmod.delete(self.boss, mine.pk)
        with self.assertRaises(sfmod.SavedFilterError):
            sfmod.delete(self.boss, True)
        self.assertEqual(sfmod.delete(self.boss, shared.pk).name, "Team view")

    def test_superuser_can_remove_anyones_and_per_user_cap(self):
        theirs = sfmod.save(self.other, self.path, "Theirs", "a=1", shared=True)[0]
        self.assertTrue(sfmod.listing(self.boss, self.path)[0]["can_delete"])
        sfmod.delete(self.boss, theirs.pk)
        for i in range(sfmod.PER_USER_MAX):
            sfmod.save(self.other, self.path, f"v{i}", f"a={i}")
        with self.assertRaises(sfmod.SavedFilterError):
            sfmod.save(self.other, self.path, "one too many", "a=1")
        sfmod.save(self.other, self.path, "v0", "a=999")                          # renaming an existing one is still fine


class SavedFilterPageTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.path = reverse("admin:core_job_changelist")

    def post(self, body):
        import json as _json
        return self.client.post(reverse("saved_filters"), _json.dumps(body), content_type="application/json")

    def test_api_save_list_delete(self):
        r = self.post({"action": "save", "path": self.path, "name": "Insurance", "query": "?job_type=insurance&p=3"}).json()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["filters"][0]["query"], "job_type=insurance")
        got = self.client.get(reverse("saved_filters") + f"?path={self.path}").json()
        self.assertEqual([f["name"] for f in got["filters"]], ["Insurance"])
        r = self.post({"action": "delete", "id": got["filters"][0]["id"]}).json()
        self.assertTrue(r["ok"] and r["filters"] == [])

    def test_api_errors(self):
        self.assertFalse(self.post({"action": "save", "path": self.path, "name": "", "query": "a=1"}).json()["ok"])
        self.assertFalse(self.post({"action": "save", "path": "/somewhere/else/", "name": "x", "query": "a=1"}).json()["ok"])
        self.assertFalse(self.post({"action": "zap"}).json()["ok"])
        self.assertFalse(self.client.get(reverse("saved_filters") + "?path=/nope/").json()["ok"])
        self.assertEqual(self.client.put(reverse("saved_filters")).status_code, 405)

    def test_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("saved_filters") + f"?path={self.path}").status_code, 302)

    def test_bar_appears_on_each_supported_page(self):
        pages = [reverse(n) for n in ("visit_list", "customer_directory", "pipeline_board", "unpaid_invoices", "profit_report",
                                      "admin:core_job_changelist", "admin:core_invoice_changelist", "admin:core_estimate_changelist",
                                      "admin:core_contact_changelist", "admin:core_property_changelist", "admin:core_timeentry_changelist", "admin:core_insuranceclaim_changelist",
                                      "admin:core_scheduleentry_changelist")]
        for url in pages + [reverse("schedule_board")]:
            with self.subTest(url=url):
                html = self.client.get(url).content.decode()
                self.assertIn('id="sf-root"', html)
                self.assertIn(reverse("saved_filters"), html)
        self.assertEqual(set(sfmod.allowed_paths()), set(pages) | {reverse("schedule_board")})


# ---------------------------------------------------------------------------
# Job profit report
# ---------------------------------------------------------------------------
from django.contrib.auth.models import Group  # noqa: E402
from . import profit as profitmod  # noqa: E402
from .models import MaterialOrder, MaterialOrderLine, SubPayment, SubWorkOrder, Subcontractor, Supplier  # noqa: E402


class ProfitBase(DashboardBase):
    def setUp(self):
        super().setUp()
        self.today = date(2026, 10, 15)
        self.crew = Employee.objects.create(name="Al Crew", role="laborer")
        EmployeePayRate.objects.create(employee=self.crew, hourly_rate_cents=2500, effective_from=date(2020, 1, 1))
        self.supplier = Supplier.objects.create(name="ABC Supply")
        self.sub = Subcontractor.objects.create(company="Top Crew LLC")

    def done(self, name="Pat Hayes", address="1 Main", contract=1000000, completed=date(2026, 9, 1), sold=date(2026, 8, 1), **kw):
        return self.job("complete", name=name, address=address, contract_total_cents=contract, completed_at=completed, sold_at=sold, **kw)

    def material(self, job, qty, unit, status="delivered"):
        o = MaterialOrder.objects.create(job=job, supplier=self.supplier, status=status)
        MaterialOrderLine.objects.create(order=o, description="Shingles", quantity=qty, unit_cost_cents=unit)

    def hours(self, job, hrs, approved=True, closed=True):
        start = timezone.now() - timedelta(days=3)
        e = TimeEntry.objects.create(employee=self.crew, job=job, clock_in=start, clock_out=start + timedelta(hours=hrs) if closed else None)
        if approved:
            TimeEntry.objects.filter(pk=e.pk).update(approved_at=timezone.now())
        return e

    def sub_pay(self, job, cents_, kind="draw"):
        wo = SubWorkOrder.objects.filter(job=job).first() or SubWorkOrder.objects.create(
            job=job, subcontractor=self.sub, scope="Install", agreed_squares=10, rate_per_square_cents=10000)
        SubPayment.objects.create(work_order=wo, kind=kind, amount_cents=cents_, paid_at=date(2026, 9, 2))


class ProfitNumbersTests(ProfitBase):
    def build(self, **p):
        p.setdefault("period", "all")
        return profitmod.build(p, today=self.today)

    def test_matches_the_job_forms_cost_summary(self):
        a = self.done()
        self.material(a, Decimal("12.5"), 4567)
        self.material(a, 3, 1000, status="draft")                  # drafts never count
        self.hours(a, 8)
        self.hours(a, 2, approved=False)
        self.hours(a, 5, closed=False)                             # still clocked in: not counted yet
        self.sub_pay(a, 200000)
        self.sub_pay(a, 50000, kind="final")
        self.sub_pay(a, 30000, kind="chargeback")
        self.invoice(a, 600000, paid=250000)
        b = self.done(name="Lee Smith", address="2 Elm", contract=0)
        self.material(b, 1, 999)
        for job in (a, b):
            row = next(r for r in self.build()["rows"] if r["id"] == job.pk)
            cs = job.cost_summary()
            self.assertEqual(
                (row["contract"], row["collected"], row["materials"], row["labor"], row["subs"], row["cost"], row["margin"], row["pct"], row["unapproved"]),
                (cs["contract_total_cents"], cs["collected_cents"], cs["materials_cents"], cs["in_house_labor_cents"], cs["sub_labor_cents"],
                 cs["total_cost_cents"], cs["margin_cents"], cs["margin_pct"], cs["unapproved_time_entries"]), job.job_number)
        row = next(r for r in self.build()["rows"] if r["id"] == a.pk)
        self.assertEqual((row["labor"], row["subs"], row["unapproved"]), (25000, 220000, 1))

    def test_flags(self):
        loss = self.done(name="Loss", contract=100000)
        self.material(loss, 1, 150000)
        nocost = self.done(name="NoCost", address="3", contract=100000)
        nocontract = self.done(name="NoContract", address="4", contract=0)
        unappr = self.done(name="Unappr", address="5", contract=500000)
        self.hours(unappr, 1, approved=False)
        flags = {r["customer"]: r["flags"] for r in self.build()["rows"]}
        self.assertEqual(flags["Loss"], ["loss"])
        self.assertEqual(flags["NoCost"], ["no_costs"])
        self.assertEqual(flags["NoContract"], ["no_contract"])
        self.assertEqual(flags["Unappr"], ["unapproved"])
        t = self.build()["total"]
        self.assertEqual((t["losses"], t["no_costs"], t["no_contract"], t["unapproved_jobs"]), (1, 1, 1, 1))

    def test_totals_and_percent_ignore_jobs_without_a_contract(self):
        a = self.done(contract=1000000)
        self.material(a, 1, 400000)                                # margin 600000
        b = self.done(name="B", address="2", contract=0)
        self.material(b, 1, 50000)                                 # a cost with nothing sold: counts in cost, not in %
        t = self.build()["total"]
        self.assertEqual((t["jobs"], t["contract"], t["cost"], t["margin"]), (2, 1000000, 450000, 550000))
        self.assertEqual(t["pct"], 60.0)

    def test_period_and_basis(self):
        self.done(name="Recent", address="1", completed=date(2026, 10, 1), sold=date(2025, 12, 1))
        self.done(name="Old", address="2", completed=date(2025, 6, 1), sold=date(2025, 5, 1))
        self.job("estimate", name="Open", address="3", contract_total_cents=1)                # never completed: never in the report
        names = lambda **p: sorted(r["customer"] for r in self.build(**p)["rows"])            # noqa: E731
        self.assertEqual(names(period="ytd"), ["Recent"])
        self.assertEqual(names(period="last_year"), ["Old"])
        self.assertEqual(names(period="30d"), ["Recent"])
        self.assertEqual(names(period="all"), ["Old", "Recent"])
        self.assertEqual(names(period="ytd", basis="sold"), [])                                # Recent was sold last year
        self.assertEqual(names(period="last_year", basis="sold"), ["Old", "Recent"])
        self.assertEqual(names(period="90d"), ["Recent"])

    def test_type_rep_and_search_filters(self):
        self.done(name="Retail Rita", address="1 Oak", sales_rep=self.rep)
        self.done(name="Claim Carl", address="2 Pine", job_type="insurance")
        names = lambda **p: sorted(r["customer"] for r in self.build(**p)["rows"])            # noqa: E731
        self.assertEqual(names(type="insurance"), ["Claim Carl"])
        self.assertEqual(names(rep=str(self.rep.pk)), ["Retail Rita"])
        self.assertEqual(names(q="pine"), ["Claim Carl"])
        self.assertEqual(names(q="rita"), ["Retail Rita"])
        self.assertEqual(self.build(rep="x", type="bogus")["filters"]["rep"], None)

    def test_sorts(self):
        small = self.done(name="Small", address="1", contract=100000, completed=date(2026, 9, 1))
        self.material(small, 1, 120000)                            # -20%
        big = self.done(name="Big", address="2", contract=2000000, completed=date(2026, 9, 3))
        self.material(big, 1, 500000)                              # 75%
        mid = self.done(name="Mid", address="3", contract=1000000, completed=date(2026, 9, 2))
        self.material(mid, 1, 600000)                              # 40%
        order = lambda s: [r["customer"] for r in self.build(sort=s)["rows"]]                 # noqa: E731
        self.assertEqual(order("newest"), ["Big", "Mid", "Small"])
        self.assertEqual(order("worst"), ["Small", "Mid", "Big"])
        self.assertEqual(order("best"), ["Big", "Mid", "Small"])
        self.assertEqual(order("margin"), ["Big", "Mid", "Small"])
        self.assertEqual(order("loss"), ["Small", "Mid", "Big"])
        self.assertEqual(order("contract"), ["Big", "Mid", "Small"])

    def test_clean_falls_back_on_nonsense(self):
        f = profitmod.clean({"basis": "x", "period": "x", "sort": "x", "type": "x", "rep": "-1", "q": "  " + "z" * 300})
        self.assertEqual((f["basis"], f["period"], f["sort"], f["type"], f["rep"]), ("completed", "ytd", "newest", "", None))
        self.assertEqual(len(f["q"]), 100)

    def test_groups(self):
        self.done(name="A", address="1", sales_rep=self.rep, contract=300000)
        self.done(name="B", address="2", contract=500000, job_type="insurance")
        r = self.build()
        self.assertEqual([g["name"] for g in r["by_rep"]], ["No sales rep", "Sam Sales"])
        self.assertEqual([g["name"] for g in r["by_type"]], ["Insurance", "Retail"])


class ProfitCsvTests(ProfitBase):
    def test_csv_rows_total_and_formula_guard(self):
        a = self.done(name="=HYPERLINK(\"x\")", address="@home", contract=1000000)
        self.material(a, 1, 250050)
        text = profitmod.as_csv(profitmod.build({"period": "all"}, today=self.today))
        import csv as _csv, io as _io
        rows = list(_csv.reader(_io.StringIO(text)))
        self.assertEqual(rows[0][0], "Job")
        self.assertEqual(rows[1][1], "'=HYPERLINK(\"x\")")
        self.assertEqual(rows[1][2], "'@home")
        self.assertEqual((rows[1][8], rows[1][10], rows[1][13], rows[1][14], rows[1][15]), ("10000.00", "2500.50", "2500.50", "7499.50", "75.0"))
        self.assertEqual((rows[-1][0], rows[-1][8], rows[-1][14]), ("TOTAL", "10000.00", "7499.50"))

    def test_empty_report_still_has_header_and_total(self):
        rows = profitmod.as_csv(profitmod.build({"period": "all"}, today=self.today)).strip().splitlines()
        self.assertEqual(len(rows), 2)


class ProfitPageTests(ProfitBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("profit_report")
        self.job_a = self.done(name="Pat Hayes", address="1 Main", completed=timezone.localdate())
        self.material(self.job_a, 1, 400000)

    def test_page_shows_numbers_and_links(self):
        html = self.client.get(self.url).content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertIn("$10,000.00", html)
        self.assertIn("$4,000.00", html)
        self.assertIn("60.0%", html)
        self.assertIn("format=csv", html)
        self.assertIn("print=1", html)
        self.assertIn(reverse("admin:core_job_change", args=[self.job_a.pk]), html)

    def test_csv_download(self):
        r = self.client.get(self.url + "?format=csv")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r["Content-Type"].startswith("text/csv"))
        self.assertIn("attachment; filename=\"job-profit-", r["Content-Disposition"])
        self.assertIn("Pat Hayes", r.content.decode())

    def test_print_view_has_no_job_links_and_is_marked_confidential(self):
        html = self.client.get(self.url + "?print=1").content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertIn("Confidential", html)
        self.assertNotIn(reverse("admin:core_job_change", args=[self.job_a.pk]), html)

    def test_names_are_escaped(self):
        Contact.objects.filter(pk=self.job_a.primary_contact_id).update(name="<i>X</i> Pat")
        for suffix in ("", "?print=1"):
            self.assertNotIn("<i>X</i>", self.client.get(self.url + suffix).content.decode())

    def test_empty_state(self):
        html = self.client.get(self.url + "?type=insurance").content.decode()
        self.assertIn("No jobs match", html)

    def test_bad_filters_do_not_break_the_page(self):
        self.assertEqual(self.client.get(self.url + "?period=zzz&sort=zzz&rep=abc&basis=").status_code, 200)

    def test_who_may_see_it(self):
        self.assertIn(self.url, self.client.get(reverse("admin:index")).content.decode())
        from .roles import ensure_groups, group_name, may_profit
        ensure_groups()
        allowed = {"owner": True, "office": True, "pm": True, "sales": False, "dispatcher": False, "crew_lead": False, "laborer": False}
        for i, (role, ok) in enumerate(allowed.items()):
            with self.subTest(role=role):
                u = get_user_model().objects.create_user(f"u{i}", password="pw", is_staff=True)
                u.groups.add(Group.objects.get(name=group_name(role)))
                u = get_user_model().objects.get(pk=u.pk)
                self.assertEqual(may_profit(u), ok)
                self.client.force_login(u)
                self.assertEqual(self.client.get(self.url).status_code, 200 if ok else 403)
                self.assertEqual(self.client.get(self.url + "?format=csv").status_code, 200 if ok else 403)
                self.assertEqual(self.client.get(self.url + "?print=1").status_code, 200 if ok else 403)

    def test_limited_user_denied_and_anonymous_redirected(self):
        self.limited_user("view_invoice")
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)


# ---------------------------------------------------------------------------
# Customer-facing estimate link
# ---------------------------------------------------------------------------
from . import estimate_share as shr  # noqa: E402
from .models import Contract  # noqa: E402

BROWSER = {"HTTP_USER_AGENT": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Safari/604.1"}


class ShareBase(EstimateBase):
    def setUp(self):
        super().setUp()
        self.contracted = StageDefinition.objects.create(key="contracted", label="Contracted", sort_order=5)
        self.est.status, self.est.sent_at = "sent", timezone.now()
        self.est.save()
        self.token = shr.ensure_token(self.est)
        self.url = reverse("estimate_public", args=[self.token])
        self.anon = self.client_class()

    def get(self, **kw):
        return self.anon.get(self.url, **{**BROWSER, **kw})

    def post(self, data, **kw):
        return self.anon.post(self.url, data, follow=True, **{**BROWSER, **kw})

    def three(self):
        self.est.delete()
        self.good, self.better, self.best = (self.tier("good", price=500000), self.tier("better", price=700000), self.tier("best", price=900000))
        for e in (self.good, self.better, self.best):
            Estimate.objects.filter(pk=e.pk).update(status="sent", sent_at=timezone.now())
        self.token = shr.ensure_token(Estimate.objects.get(pk=self.better.pk))
        self.url = reverse("estimate_public", args=[self.token])


class ShareLinkTests(ShareBase):
    def test_token_is_long_random_and_stable(self):
        self.assertGreaterEqual(len(self.token), 40)
        self.assertEqual(shr.ensure_token(Estimate.objects.get(pk=self.est.pk)), self.token)
        other = Estimate.objects.create(job=self.job, version=2)
        self.assertNotEqual(shr.ensure_token(other), self.token)

    def test_page_shows_estimate_and_never_cost_or_private_data(self):
        r = self.get()
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        for text in ("Acme Roofing", "Pat Customer", "12 Oak St", "Architectural shingles", "$10,121.92", "Accept estimate", "LIC-4242"):
            self.assertIn(text, html)
        for secret in ("312.34", "43.21", "501-555-0100", "pat@example.com"):
            self.assertNotIn(secret, html)
        self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(r["Referrer-Policy"], "same-origin")
        self.assertIn("no-store", r["Cache-Control"])

    def test_unknown_draft_and_replaced_links_are_a_polite_404(self):
        for url in (reverse("estimate_public", args=["nope"]), reverse("estimate_public", args=["x" * 70])):
            r = self.anon.get(url)
            self.assertEqual(r.status_code, 404)
            self.assertContains(r, "isn't available", status_code=404)
        Estimate.objects.filter(pk=self.est.pk).update(sent_at=None, status="draft")
        self.assertEqual(self.get().status_code, 404)
        Estimate.objects.filter(pk=self.est.pk).update(sent_at=timezone.now(), status="sent")
        new = shr.new_token(Estimate.objects.get(pk=self.est.pk))
        self.assertEqual(self.get().status_code, 404)
        self.assertEqual(self.anon.get(reverse("estimate_public", args=[new]), **BROWSER).status_code, 200)

    def test_views_are_counted_for_customers_only(self):
        self.get()
        self.get()
        self.get(HTTP_USER_AGENT="Slackbot-LinkExpanding 1.0")
        self.get(HTTP_USER_AGENT="")
        self.client.get(self.url, **BROWSER)                       # the boss is logged in: staff looking does not count
        e = Estimate.objects.get(pk=self.est.pk)
        self.assertEqual(e.view_count, 2)
        self.assertTrue(e.first_viewed_at and e.last_viewed_at)
        self.assertIn("Opened 2 times", shr.summary(e)["text"])

    def test_good_better_best_show_together_unless_shared_alone(self):
        self.three()
        html = self.get().content.decode()
        for label in ("Good", "Better", "Best"):
            self.assertIn(label, html)
        Estimate.objects.filter(pk=self.better.pk).update(share_only=True)
        html = self.get().content.decode()
        self.assertIn("better roof", html)
        self.assertNotIn("best roof", html)


class ShareAcceptTests(ShareBase):
    def test_accepting_records_everything(self):
        r = self.post({"action": "accept", "option": self.est.pk, "name": "Pat Customer", "agree": "1"}, REMOTE_ADDR="203.0.113.7")
        self.assertContains(r, "Your acceptance was received")
        self.assertContains(r, "Accepted by Pat Customer")
        e = Estimate.objects.get(pk=self.est.pk)
        self.assertEqual((e.status, e.decided_name, e.decided_ip, e.accepted_total_cents), ("accepted", "Pat Customer", "203.0.113.7", 1012192))
        self.assertIsNotNone(e.accepted_at)
        job = Job.objects.get(pk=self.job.pk)
        self.assertEqual(job.contract_total_cents, 1012192)
        self.assertEqual(job.stage.key, "contracted")
        self.assertIsNotNone(job.sold_at)
        c = Contract.objects.get()
        self.assertEqual((c.job_id, c.estimate_id, c.signer_name), (self.job.pk, self.est.pk, "Pat Customer"))
        self.assertTrue(Note.objects.filter(job=job, body__contains="accepted").exists())
        self.assertEqual(JobStageHistory.objects.filter(job=job, to_stage=self.contracted).count(), 1)

    def test_pick_one_of_three_and_the_others_are_declined(self):
        self.three()
        self.post({"action": "accept", "option": self.better.pk, "name": "Pat C", "agree": "1"})
        status = {e.tier: e.status for e in Estimate.objects.filter(job=self.job)}
        self.assertEqual(status, {"good": "declined", "better": "accepted", "best": "declined"})
        self.assertEqual(Job.objects.get(pk=self.job.pk).contract_total_cents, 700000)

    def test_cannot_accept_twice(self):
        self.post({"action": "accept", "option": self.est.pk, "name": "Pat C", "agree": "1"})
        r = self.post({"action": "accept", "option": self.est.pk, "name": "Someone Else", "agree": "1"})
        self.assertContains(r, "already accepted")
        self.assertEqual(Contract.objects.count(), 1)

    def test_other_jobs_option_is_rejected(self):
        site = Property.objects.create(contact=self.contact, address="9 Elm", city="LR")
        other_job = Job.objects.create(site=site, primary_contact=self.contact, stage=self.contracted)
        foreign = Estimate.objects.create(job=other_job, version=1, status="sent", sent_at=timezone.now())
        EstimateLine.objects.create(estimate=foreign, description="x", quantity=1, unit_price_cents=100)
        r = self.post({"action": "accept", "option": foreign.pk, "name": "Pat C", "agree": "1"})
        self.assertContains(r, "choose one of the options")
        self.assertEqual(Estimate.objects.get(pk=foreign.pk).status, "sent")

    def test_name_and_checkbox_are_required(self):
        self.assertContains(self.post({"action": "accept", "option": self.est.pk, "name": "P", "agree": "1"}), "full name")
        self.assertContains(self.post({"action": "accept", "option": self.est.pk, "name": "Pat C"}), "tick the box")
        self.assertEqual(Estimate.objects.get(pk=self.est.pk).status, "sent")

    def test_expired_estimate_cannot_be_accepted_online(self):
        Estimate.objects.filter(pk=self.est.pk).update(sent_at=timezone.now() - timedelta(days=45))
        html = self.get().content.decode()
        self.assertIn("expired", html)
        self.assertNotIn("Accept estimate", html)
        self.assertContains(self.post({"action": "accept", "option": self.est.pk, "name": "Pat C", "agree": "1"}), "has expired")
        BrandSettings.objects.filter(pk=1).update(estimate_valid_days=0)                 # 0 = never expires
        self.assertIn("Accept estimate", self.get().content.decode())

    def test_a_later_stage_job_is_not_moved_back(self):
        done = StageDefinition.objects.create(key="complete", label="Complete", sort_order=9)
        Job.objects.filter(pk=self.job.pk).update(stage=done)
        self.post({"action": "accept", "option": self.est.pk, "name": "Pat C", "agree": "1"})
        self.assertEqual(Job.objects.get(pk=self.job.pk).stage.key, "complete")
        self.assertEqual(Job.objects.get(pk=self.job.pk).contract_total_cents, 1012192)

    def test_nothing_changes_without_a_contracted_stage_defined(self):
        self.contracted.delete()
        self.post({"action": "accept", "option": self.est.pk, "name": "Pat C", "agree": "1"})
        self.assertEqual(Job.objects.get(pk=self.job.pk).stage.key, "lead")
        self.assertEqual(Estimate.objects.get(pk=self.est.pk).status, "accepted")

    def test_name_is_stored_as_text_and_shown_escaped(self):
        self.post({"action": "accept", "option": self.est.pk, "name": "<b>Pat</b> C", "agree": "1"})
        html = self.get().content.decode()
        self.assertNotIn("<b>Pat</b>", html)
        self.assertIn("&lt;b&gt;Pat&lt;/b&gt; C", html)


class ShareDeclineAskTests(ShareBase):
    def test_decline_marks_all_options_and_keeps_the_reason(self):
        self.three()
        r = self.post({"action": "decline", "reason": "Went with someone cheaper"})
        self.assertContains(r, "was declined")
        self.assertEqual({e.status for e in Estimate.objects.filter(job=self.job)}, {"declined"})
        self.assertTrue(Note.objects.filter(job=self.job, body__contains="someone cheaper").exists())
        self.assertNotContains(self.get(), "Accept estimate")
        self.assertContains(self.post({"action": "accept", "option": self.better.pk, "name": "Pat C", "agree": "1"}), "was declined")

    def test_question_is_saved_on_the_job(self):
        r = self.post({"action": "ask", "message": "Can you do it in May?", "name": "Pat", "reply_to": "501-555-0100"})
        self.assertContains(r, "question was sent")
        c = Communication.objects.get()
        self.assertEqual((c.direction, c.job_id, c.contact_id), ("in", self.job.pk, self.contact.pk))
        self.assertIn("Can you do it in May?", c.body)
        self.assertIn("501-555-0100", c.body)
        self.assertContains(self.post({"action": "ask", "message": " "}), "type your question")

    def test_questions_are_rate_limited(self):
        for i in range(shr.QUESTIONS_PER_HOUR):
            self.post({"action": "ask", "message": f"question {i}"})
        self.assertContains(self.post({"action": "ask", "message": "one more"}), "call us")
        self.assertEqual(Communication.objects.count(), shr.QUESTIONS_PER_HOUR)

    def test_unknown_action_and_wrong_method(self):
        self.assertContains(self.post({"action": "zap"}), "not understood")
        self.assertEqual(self.anon.put(self.url).status_code, 405)

    def test_csrf_is_enforced_for_customers(self):
        strict = self.client_class(enforce_csrf_checks=True)
        r = strict.post(self.url, {"action": "decline"}, **BROWSER)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(Estimate.objects.get(pk=self.est.pk).status, "sent")


@override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test")
class ShareMailTests(ShareBase):
    def test_office_and_customer_are_emailed_on_accept(self):
        self.post({"action": "accept", "option": self.est.pk, "name": "Pat Customer", "agree": "1"})
        by_to = {tuple(m.to): m for m in _mail.outbox}
        self.assertIn("Estimate accepted", by_to[("office@acme.test",)].subject)
        self.assertIn("$10,121.92", by_to[("office@acme.test",)].body)
        self.assertIn("We received your estimate acceptance", by_to[("pat@example.com",)].subject)

    def test_office_is_emailed_for_questions_and_declines(self):
        self.post({"action": "ask", "message": "When can you start?"})
        self.post({"action": "decline"})
        subjects = [m.subject for m in _mail.outbox]
        self.assertTrue(any("Question about estimate" in s for s in subjects))
        self.assertTrue(any("Estimate declined" in s for s in subjects))

    def test_a_mail_failure_never_undoes_an_acceptance(self):
        with mock.patch("core.estimate_share.send_mail", side_effect=OSError("smtp down")):
            r = self.post({"action": "accept", "option": self.est.pk, "name": "Pat Customer", "agree": "1"})
        self.assertContains(r, "Your acceptance was received")
        self.assertEqual(Estimate.objects.get(pk=self.est.pk).status, "accepted")

    def test_the_estimate_email_carries_the_link_and_turns_it_on(self):
        fresh = Estimate.objects.create(job=self.job, version=2)
        EstimateLine.objects.create(estimate=fresh, description="Roof", quantity=1, unit_price_cents=100000)
        self.client.post(reverse("estimate_email", args=[fresh.pk]), {"to": "pat@example.com", "subject": "S", "message": "Hi"}, follow=True)
        fresh = Estimate.objects.get(pk=fresh.pk)
        self.assertEqual(fresh.status, "sent")
        m = _mail.outbox[-1]
        link = f"/e/{fresh.share_token}/"
        self.assertIn(link, m.body)
        self.assertIn(link, m.alternatives[0].content)
        self.assertIn("View &amp; accept your estimate online", m.alternatives[0].content)
        self.assertEqual(self.anon.get(link, **BROWSER).status_code, 200)

    def test_a_failed_email_does_not_turn_the_link_on(self):
        fresh = Estimate.objects.create(job=self.job, version=2)
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("down")):
            self.client.post(reverse("estimate_email", args=[fresh.pk]), {"to": "pat@example.com", "subject": "S", "message": "Hi"}, follow=True)
        fresh = Estimate.objects.get(pk=fresh.pk)
        self.assertEqual((fresh.status, fresh.sent_at), ("draft", None))
        self.assertEqual(self.anon.get(reverse("estimate_public", args=[shr.ensure_token(fresh)]), **BROWSER).status_code, 404)


class ShareOfficeTests(ShareBase):
    def test_make_live_marks_draft_sent_and_replace_link(self):
        draft = Estimate.objects.create(job=self.job, version=2)
        EstimateLine.objects.create(estimate=draft, description="Roof", quantity=1, unit_price_cents=100000)
        page = self.page(draft).content.decode()
        self.assertIn("not live yet", page)
        self.assertNotIn("/e/", page)
        r = self.client.post(reverse("estimate_share", args=[draft.pk]), {"action": "live"}, follow=True)
        self.assertContains(r, "The customer link is live")
        draft.refresh_from_db()
        self.assertEqual(draft.status, "sent")
        self.assertIn(f"/e/{draft.share_token}/", r.content.decode())
        old = draft.share_token
        self.client.post(reverse("estimate_share", args=[draft.pk]), {"action": "new"}, follow=True)
        draft.refresh_from_db()
        self.assertNotEqual(draft.share_token, old)
        self.assertEqual(self.anon.get(reverse("estimate_public", args=[old]), **BROWSER).status_code, 404)

    def test_panel_shows_whether_the_customer_opened_it(self):
        self.assertIn("Not opened yet", self.page().content.decode())
        self.get()
        self.assertIn("Opened 1 time.", self.page().content.decode())
        self.post({"action": "accept", "option": self.est.pk, "name": "Pat Customer", "agree": "1"})
        self.assertIn("Accepted online by Pat Customer", self.page().content.decode())

    def test_only_people_who_can_change_estimates_may_share(self):
        self.client.force_login(self.laborer)
        self.assertEqual(self.client.post(reverse("estimate_share", args=[self.est.pk]), {"action": "new"}).status_code, 403)
        self.anon.logout()
        self.assertEqual(self.anon.post(reverse("estimate_share", args=[self.est.pk]), {"action": "new"}).status_code, 302)

    def test_admin_form_shows_status_without_the_secret(self):
        html = self.client.get(reverse("admin:core_estimate_change", args=[self.est.pk])).content.decode()
        self.assertIn("Not opened yet", html)
        self.assertNotIn(self.token, html)


# ---------------------------------------------------------------------------
# Review requests
# ---------------------------------------------------------------------------
from . import reviews as rev  # noqa: E402
from .models import ReviewRequest  # noqa: E402

REVIEW_LINK = "https://g.page/r/abc123/review"


class ReviewBase(EstimateBase):
    def setUp(self):
        super().setUp()
        BrandSettings.objects.filter(pk=1).update(review_url=REVIEW_LINK)
        self.today = timezone.localdate()
        Job.objects.filter(pk=self.job.pk).update(completed_at=self.today - timedelta(days=3))
        self.anon = self.client_class()

    def act(self, action, job=None, **kw):
        import json as _json
        r = self.client.post(reverse("review_act"), _json.dumps({"job": (job or self.job).pk, "action": action}), content_type="application/json", **kw)
        return r.json()

    def asked(self):
        self.act("mark_text")
        return ReviewRequest.objects.get(job=self.job)


class ReviewPlanTests(ReviewBase):
    def test_finished_recent_jobs_are_ready_and_get_a_private_link(self):
        p = rev.plan(today=self.today)
        self.assertEqual([r["job"].pk for r in p["ready"]], [self.job.pk])
        row = p["ready"][0]
        self.assertEqual((row["customer"], row["days_ago"], row["can_text"], row["can_email"]), ("Pat Customer", 3, True, True))
        self.assertIn("Hi Pat, thank you for choosing Acme Roofing", row["message"])
        self.assertIn(f"/r/{row['req'].token}/", row["message"])
        self.assertTrue(row["sms_link"].startswith("sms:+15015550100?&body=Hi%20Pat"))
        self.assertTrue(row["mail_link"].startswith("mailto:pat@example.com?subject="))
        self.assertGreaterEqual(len(row["req"].token), 30)

    def test_who_is_left_out(self):
        old = Job.objects.create(site=self.job.site, primary_contact=self.contact, stage=self.job.stage, completed_at=self.today - timedelta(days=rev.WINDOW_DAYS + 1))
        notdone = Job.objects.create(site=self.job.site, primary_contact=self.contact, stage=self.job.stage)
        lost_stage = StageDefinition.objects.create(key="lost", label="Lost", sort_order=9)
        lost = Job.objects.create(site=self.job.site, primary_contact=self.contact, stage=lost_stage, completed_at=self.today - timedelta(days=2))
        ids = [r["job"].pk for r in rev.plan(today=self.today)["ready"]]
        self.assertEqual(ids, [self.job.pk])
        for j in (old, notdone, lost):
            self.assertNotIn(j.pk, ids)

    def test_outstanding_balance_is_shown(self):
        inv = Invoice.objects.create(job=self.job, status="sent")
        InvoiceLine.objects.create(invoice=inv, description="Roof", quantity=1, unit_price_cents=100000)
        Payment.objects.create(invoice=inv, method="check", amount_cents=40000, received_at=self.today)
        Invoice.objects.create(job=self.job, status="draft")
        self.assertEqual(rev.plan(today=self.today)["ready"][0]["balance"], 60000)

    def test_message_template_and_fallback(self):
        BrandSettings.objects.filter(pk=1).update(review_message="Thanks {first_name} from {company}! {link}")
        row = rev.plan(today=self.today)["ready"][0]
        self.assertTrue(row["message"].startswith("Thanks Pat from Acme Roofing! http") or row["message"].startswith("Thanks Pat from Acme Roofing! /r/"))
        BrandSettings.objects.filter(pk=1).update(review_message="Broken {oops")
        self.assertIn("thank you for choosing", rev.plan(today=self.today)["ready"][0]["message"])

    def test_branding_form_validates_review_settings(self):
        base = {"company_name": "X", "primary_color": "#7c3aed", "estimate_valid_days": "30", "reminder_send_hour": "16", "reminder_message": REMINDER_DEFAULT, "_save": "Save"}
        url = reverse("admin:core_brandsettings_change", args=[1])
        for extra, expect in (({"review_url": "http://g.page/x"}, "must start with https"), ({"review_message": "Thanks {nope} {link}"}, "Unknown placeholder"),
                              ({"review_message": "Thanks, please review"}, "Put {link}"), ({"review_message": "Thanks {link"}, "stray")):
            with self.subTest(extra=extra):
                self.assertContains(self.client.post(url, {**base, **extra}), expect)
        r = self.client.post(url, {**base, "review_url": REVIEW_LINK, "review_message": "Thanks {first_name}! {link}"})
        self.assertEqual(r.status_code, 302)


class ReviewActionTests(ReviewBase):
    def test_marking_a_text_records_it_and_logs_a_message(self):
        d = self.act("mark_text")
        self.assertTrue(d["ok"], d)
        req = ReviewRequest.objects.get(job=self.job)
        self.assertEqual((req.status, req.channel, req.asked_count, req.asked_by_id), ("asked", "sms", 1, self.boss.pk))
        c = Communication.objects.get()
        self.assertEqual((c.channel, c.direction, c.job_id), ("sms", "out", self.job.pk))
        self.assertEqual(rev.plan(today=self.today)["ready"], [])
        self.assertEqual(rev.plan(today=self.today)["stats"]["asked"], 1)

    def test_cannot_ask_again_within_two_weeks_but_can_later(self):
        self.act("mark_text")
        d = self.act("mark_email")
        self.assertFalse(d["ok"])
        self.assertIn("Wait 14 days", d["error"])
        ReviewRequest.objects.filter(job=self.job).update(asked_at=timezone.now() - timedelta(days=15))
        self.assertTrue(self.act("mark_email")["ok"])
        self.assertEqual(ReviewRequest.objects.get(job=self.job).asked_count, 2)

    def test_needs_the_review_link(self):
        BrandSettings.objects.filter(pk=1).update(review_url="")
        d = self.act("mark_text")
        self.assertFalse(d["ok"])
        self.assertIn("review link", d["error"])
        self.assertFalse(ReviewRequest.objects.filter(status="asked").exists())

    def test_text_opt_out_and_missing_number(self):
        Contact.objects.filter(pk=self.contact.pk).update(sms_opt_out=True)
        self.assertIn("asked not to get texts", self.act("mark_text")["error"])
        Contact.objects.filter(pk=self.contact.pk).update(sms_opt_out=False, phone="")
        self.assertIn("no phone number", self.act("mark_text")["error"])
        Contact.objects.filter(pk=self.contact.pk).update(email="")
        self.assertIn("no email", self.act("mark_email")["error"])

    def test_send_text_goes_through_twilio_and_failures_change_nothing(self):
        with mock.patch("core.sms.configured", return_value=True), mock.patch("core.sms.send", return_value="SM1") as sent:
            self.assertTrue(self.act("send_text")["ok"])
        self.assertEqual(sent.call_count, 1)
        self.assertIn("/r/", sent.call_args[0][1])
        ReviewRequest.objects.filter(job=self.job).delete()
        Communication.objects.all().delete()
        with mock.patch("core.sms.send", side_effect=rev.sms.SmsError("Could not reach Twilio.")):
            d = self.act("send_text")
        self.assertFalse(d["ok"])
        self.assertFalse(ReviewRequest.objects.filter(status="asked").exists())
        self.assertFalse(Communication.objects.exists())

    def test_twilio_stop_reply_marks_the_customer_opted_out(self):
        with mock.patch("core.sms.send", side_effect=rev.sms.SmsError("blocked", rev.sms.OPTED_OUT_CODE)):
            self.act("send_text")
        self.contact.refresh_from_db()
        self.assertTrue(self.contact.sms_opt_out)

    @override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test")
    def test_send_email(self):
        self.assertTrue(self.act("send_email")["ok"])
        m = _mail.outbox[0]
        self.assertEqual((m.to, m.reply_to), (["pat@example.com"], ["office@acme.test"]))
        self.assertIn("/r/", m.body)
        self.assertIn("Acme Roofing", m.from_email)
        self.assertEqual(ReviewRequest.objects.get(job=self.job).channel, "email")

    def test_send_email_without_mail_set_up_or_when_it_fails(self):
        with override_settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}}):
            self.assertIn("not set up", self.act("send_email")["error"])
        with override_settings(MAILERS=LOCMEM), mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("down")):
            self.assertIn("could not be sent", self.act("send_email")["error"])
        self.assertFalse(ReviewRequest.objects.filter(status="asked").exists())

    def test_skip_and_ask_anyway(self):
        self.assertTrue(self.act("skip")["ok"])
        self.assertEqual(rev.plan(today=self.today)["ready"], [])
        self.assertIn("Ask anyway", self.client.get(reverse("review_requests")).content.decode())
        self.assertIn("chose not to ask", self.act("mark_text")["error"])
        self.act("unskip")
        self.assertEqual(len(rev.plan(today=self.today)["ready"]), 1)
        self.assertTrue(self.act("mark_text")["ok"])

    def test_bad_requests(self):
        import json as _json
        for body in ('{"job": "x", "action": "skip"}', '{"job": 99999, "action": "skip"}', '[]', f'{{"job": {self.job.pk}, "action": "zap"}}'):
            r = self.client.post(reverse("review_act"), body, content_type="application/json")
            self.assertEqual(r.json()["ok"], False, body)
        self.assertEqual(self.client.get(reverse("review_act")).status_code, 405)


class ReviewPermissionAndPageTests(ReviewBase):
    def test_page_lists_and_escapes(self):
        Contact.objects.filter(pk=self.contact.pk).update(name="<i>X</i> Pat")
        html = self.client.get(reverse("review_requests")).content.decode()
        self.assertNotIn("<i>X</i>", html)
        self.assertIn("Text from my phone", html)
        self.assertIn(reverse("review_requests"), self.client.get(reverse("admin:index")).content.decode())

    def test_warns_when_no_review_link(self):
        BrandSettings.objects.filter(pk=1).update(review_url="")
        self.assertIn("Add your Google review link first", self.client.get(reverse("review_requests")).content.decode())

    def test_who_may_use_it(self):
        self.client.force_login(self.laborer)
        self.assertEqual(self.client.get(reverse("review_requests")).status_code, 403)
        self.assertFalse(self.act("skip")["ok"])
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(reverse("review_requests")).status_code, 200)
        self.anon.logout()
        self.assertEqual(self.anon.get(reverse("review_requests")).status_code, 302)


class ReviewCustomerPageTests(ReviewBase):
    def setUp(self):
        super().setUp()
        self.req = self.asked()
        self.url = reverse("review_public", args=[self.req.token])

    def get(self, **kw):
        return self.anon.get(self.url, **{**BROWSER, **kw})

    def test_page_offers_the_review_and_a_private_message_equally(self):
        r = self.get()
        html = r.content.decode()
        self.assertContains(r, "Thank you, Pat!")
        self.assertIn(reverse("review_go", args=[self.req.token]), html)
        self.assertIn("Write to us privately", html)
        self.assertNotIn(REVIEW_LINK, html)                       # the real link is only reached through the tracked button
        self.assertEqual((r["X-Robots-Tag"], r["Referrer-Policy"]), ("noindex, nofollow", "same-origin"))

    def test_links_for_unasked_or_unknown_tokens_do_not_work(self):
        self.assertEqual(self.anon.get(reverse("review_public", args=["nope"])).status_code, 404)
        ReviewRequest.objects.filter(pk=self.req.pk).update(status="pending")
        self.assertEqual(self.get().status_code, 404)
        self.assertEqual(self.anon.get(reverse("review_go", args=[self.req.token])).status_code, 404)

    def test_open_and_click_tracking_ignores_staff_and_robots(self):
        self.get()
        self.get(HTTP_USER_AGENT="Slackbot-LinkExpanding 1.0")
        self.client.get(self.url, **BROWSER)
        req = ReviewRequest.objects.get(pk=self.req.pk)
        self.assertEqual(req.view_count, 1)
        self.assertIsNotNone(req.opened_at)
        self.assertIsNone(req.clicked_at)
        r = self.anon.get(reverse("review_go", args=[self.req.token]), **BROWSER)
        self.assertEqual((r.status_code, r["Location"]), (302, REVIEW_LINK))
        self.assertIsNotNone(ReviewRequest.objects.get(pk=self.req.pk).clicked_at)
        self.assertEqual(rev.plan(today=self.today)["asked"][0]["state"], "clicked")

    def test_private_feedback_is_saved_and_the_office_emailed(self):
        with override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test"):
            r = self.anon.post(self.url, {"message": "The gutter is bent.", "name": "Pat"}, follow=True, **BROWSER)
            self.assertContains(r, "Thank you for telling us")
            self.assertIn("Customer feedback", _mail.outbox[-1].subject)
        req = ReviewRequest.objects.get(pk=self.req.pk)
        self.assertIn("gutter is bent", req.feedback)
        c = Communication.objects.filter(direction="in").get()
        self.assertIn("gutter is bent", c.body)
        self.assertEqual(rev.plan(today=self.today)["asked"][0]["state"], "feedback")
        page = self.client.get(reverse("review_requests")).content.decode()
        self.assertIn("gutter is bent", page)

    def test_feedback_needs_text_and_cannot_be_spammed(self):
        self.assertContains(self.anon.post(self.url, {"message": " "}, follow=True, **BROWSER), "type your message")
        self.anon.post(self.url, {"message": "First"}, follow=True, **BROWSER)
        self.assertContains(self.anon.post(self.url, {"message": "Second"}, follow=True, **BROWSER), "just sent")
        self.assertEqual(Communication.objects.filter(direction="in").count(), 1)

    def test_feedback_is_shown_escaped_and_csrf_is_enforced(self):
        self.anon.post(self.url, {"message": "<script>alert(1)</script>"}, follow=True, **BROWSER)
        self.assertNotIn("<script>alert(1)</script>", self.client.get(reverse("review_requests")).content.decode())
        strict = self.client_class(enforce_csrf_checks=True)
        self.assertEqual(strict.post(self.url, {"message": "hi"}, **BROWSER).status_code, 403)


# ---------------------------------------------------------------------------
# Branded sign-in page, app name and home-screen icon
# ---------------------------------------------------------------------------
from . import app_icon  # noqa: E402


class _BrandHelpers(PipelineTestBase):
    """The setup and helpers of BrandSettingsTests, without re-running its tests."""

    def setUp(self):
        super().setUp()
        self._media = tempfile.mkdtemp()
        self._ov = override_settings(MEDIA_ROOT=self._media)
        self._ov.enable()
        self.client.force_login(self.boss)

    def tearDown(self):
        self._ov.disable()
        shutil.rmtree(self._media, ignore_errors=True)
        super().tearDown()

    def save_brand(self, **kw):
        b = BrandSettings.objects.filter(pk=1).first() or BrandSettings()
        for k, v in kw.items():
            setattr(b, k, v)
        b.save()
        return b

    def png(self, name="logo.png"):
        return SimpleUploadedFile(name, make_image(size=(32, 32), fmt="PNG"), content_type="image/png")


class SignInBrandingTests(_BrandHelpers):
    def setUp(self):
        super().setUp()
        self.anon = self.client_class()
        self.login = reverse("admin:login")

    def page(self):
        r = self.anon.get(self.login)
        self.assertEqual(r.status_code, 200)
        return r.content.decode()

    def test_stock_sign_in_page_still_works_and_has_no_return_to_site_link(self):
        html = self.page()
        self.assertIn("Welcome back to", html)
        self.assertIn("Topside", html)
        self.assertNotIn("Return to site", html)
        self.assertNotIn("login-logo", html)
        r = self.anon.post(self.login, {"username": "boss", "password": "pw"})
        self.assertEqual(r.status_code, 302)

    def test_company_logo_headline_and_note_appear(self):
        self.save_brand(company_name="Ridge Roofing", login_headline="Crew sign-in", login_note="Forgot your password? Call 501-555-0101.",
                        logo=self.png("wide.png"), logo_dark=self.png("wide-dark.png"))
        html = self.page()
        self.assertIn("/media/brand/wide.png", html)
        self.assertIn("/media/brand/wide-dark", html)
        self.assertIn("Crew sign-in", html)
        self.assertNotIn("Welcome back to", html)
        self.assertIn("Forgot your password? Call 501-555-0101.", html)

    def test_icon_is_used_when_there_is_no_wide_logo(self):
        self.save_brand(icon=self.png("mark.png"))
        html = self.page()
        self.assertIn("/media/brand/mark", html)
        self.assertIn("Welcome back to", html)

    def test_text_is_escaped(self):
        self.save_brand(login_headline="<script>alert(1)</script>", login_note="<b>hi</b>")
        html = self.page()
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("<b>hi</b>", html)
        self.assertIn("&lt;b&gt;hi&lt;/b&gt;", html)

    def test_photo_beside_the_form_only_when_uploaded(self):
        self.assertNotIn("background-image", self.page())
        self.save_brand(login_image=SimpleUploadedFile("crew.jpg", PNG, content_type="image/jpeg"))
        self.assertIn("/media/brand/crew", self.page())
        self.assertEqual(self.anon.get("/media/brand/" + BrandSettings.objects.get().login_image.name.split("/")[-1]).status_code, 200)   # public: shown before sign-in

    def test_password_pages_and_other_screens_are_not_broken(self):
        self.save_brand(login_note="x")
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)

    def test_pages_advertise_the_app_to_phones(self):
        self.save_brand(company_name="Ridge Roofing")
        for html in (self.page(), self.client.get(reverse("admin:index")).content.decode()):
            self.assertIn('rel="manifest"', html)
            self.assertIn("/manifest.webmanifest?v=", html)
            self.assertIn('rel="apple-touch-icon"', html)
            self.assertIn("/brand/app-icon-180.png?v=", html)

    def test_branding_form_saves_the_new_fields_and_checks_the_photo(self):
        url = reverse("admin:core_brandsettings_change", args=[1])
        self.client.get(reverse("admin:core_brandsettings_changelist"))
        base = {"company_name": "X", "primary_color": "#7c3aed", "estimate_valid_days": "30", "reminder_send_hour": "16", "reminder_message": REMINDER_DEFAULT, "_save": "Save"}
        r = self.client.post(url, {**base, "login_headline": "Hello crew", "login_note": "Call the office", "app_name": "Ridge CRM"})
        self.assertEqual(r.status_code, 302)
        b = BrandSettings.objects.get()
        self.assertEqual((b.login_headline, b.login_note, b.app_name), ("Hello crew", "Call the office", "Ridge CRM"))
        r = self.client.post(url, {**base, "login_image": SimpleUploadedFile("x.gif", PNG, content_type="image/gif")})
        self.assertContains(r, "must be a JPG, PNG or WebP")
        big = SimpleUploadedFile("big.jpg", b"0" * (branding.LOGIN_IMAGE_MAX_BYTES + 1), content_type="image/jpeg")
        self.assertContains(self.client.post(url, {**base, "login_image": big}), "too large")
        self.assertContains(self.client.get(url), "Sign-in page and phone app name")

    def test_replaced_photo_is_cleaned_up(self):
        import os
        self.save_brand(login_image=SimpleUploadedFile("a.jpg", PNG, content_type="image/jpeg"))
        first = BrandSettings.objects.get().login_image.path
        self.assertTrue(os.path.exists(first))
        self.save_brand(login_image=SimpleUploadedFile("b.jpg", PNG, content_type="image/jpeg"))
        self.assertFalse(os.path.exists(first))


class AppIconTests(_BrandHelpers):
    def setUp(self):
        super().setUp()
        self.anon = self.client_class()

    def test_names(self):
        b = BrandSettings(company_name="Ridge Roofing and Exteriors")
        self.assertEqual((app_icon.app_name(b), app_icon.short_name(b)), ("Ridge Roofing and Exteriors", "Ridge Roofin"))
        b.app_name = "Ridge CRM"
        self.assertEqual((app_icon.app_name(b), app_icon.short_name(b)), ("Ridge CRM", "Ridge CRM"))
        self.assertEqual(app_icon.app_name(BrandSettings()), "Topside")

    def test_manifest_is_public_and_correct(self):
        self.save_brand(company_name="Ridge Roofing", primary_color="#1e40af", app_name="Ridge CRM")
        r = self.anon.get(reverse("app_manifest"))
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/manifest+json"))
        data = r.json()
        self.assertEqual((data["name"], data["short_name"], data["theme_color"], data["display"], data["start_url"]), ("Ridge CRM", "Ridge CRM", "#1e40af", "standalone", "/admin/"))
        self.assertEqual([i["sizes"] for i in data["icons"]], ["192x192", "512x512"])
        for icon in data["icons"]:
            self.assertEqual(self.anon.get(icon["src"]).status_code, 200)

    def test_icons_are_real_pngs_of_the_right_size(self):
        from io import BytesIO

        from PIL import Image
        for size in app_icon.SIZES:
            r = self.anon.get(reverse("app_icon", args=[size]))
            self.assertEqual((r.status_code, r["Content-Type"]), (200, "image/png"))
            img = Image.open(BytesIO(r.content))
            self.assertEqual((img.format, img.size), ("PNG", (size, size)))
        self.assertEqual(self.anon.get("/brand/app-icon-100.png").status_code, 404)

    def test_stock_icon_uses_the_brand_color_and_follows_changes(self):
        from io import BytesIO

        from PIL import Image
        self.save_brand(primary_color="#b91c1c")
        img = Image.open(BytesIO(self.anon.get(reverse("app_icon", args=[192])).content)).convert("RGB")
        self.assertEqual(img.getpixel((2, 2)), (185, 28, 28))
        self.assertTrue(any(img.getpixel((x, 96)) == (255, 255, 255) or img.getpixel((x, 96))[0] > 240 for x in range(192)))      # the white roof is drawn

    def test_uploaded_icon_is_used_but_svg_and_broken_files_fall_back(self):
        from io import BytesIO

        from PIL import Image

        def corner():
            return Image.open(BytesIO(self.anon.get(reverse("app_icon", args=[192])).content)).convert("RGB").getpixel((2, 2))
        self.save_brand(primary_color="#b91c1c", icon=SimpleUploadedFile("mark.png", make_image(size=(64, 64), fmt="PNG", color=(10, 20, 200)), content_type="image/png"))
        self.assertEqual(corner(), (255, 255, 255))                   # their icon, centered on white
        self.save_brand(icon=SimpleUploadedFile("mark.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", content_type="image/svg+xml"))
        self.assertEqual(corner(), (185, 28, 28))                     # SVG can't be resized here: stock icon in brand color
        self.save_brand(icon=SimpleUploadedFile("broken.png", b"not a picture", content_type="image/png"))
        self.assertEqual(corner(), (185, 28, 28))


# ---------------------------------------------------------------------------
# Touch support on the boards (the drag itself is JavaScript; these check it is wired in and offered)
# ---------------------------------------------------------------------------
class BoardTouchWiringTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.job("scheduled", name="Pat Hayes", address="1 Main")

    def test_both_boards_carry_the_touch_code_and_hint(self):
        for name, hint in (("pipeline_board", "press and hold first"), ("schedule_board", "press and hold first")):
            with self.subTest(board=name):
                html = self.client.get(reverse(name)).content.decode()
                self.assertIn(hint, html)
                self.assertIn("Kit.guardTouch", html)
                self.assertIn("Kit.HOLD_MS", html)
                self.assertIn("-webkit-touch-callout: none", html)
                self.assertNotIn("e.pointerType === 'touch') return", html)       # the old "mouse only" switch is gone

    def test_the_shared_helpers_exist(self):
        html = self.client.get(reverse("pipeline_board")).content.decode()
        for name in ("HOLD_MS", "SLOP", "buzz", "guardTouch", "edgeStepY"):
            self.assertIn(name, html)

    def test_people_who_cannot_edit_get_no_drag_hint(self):
        self.limited_user("view_job", "view_stagedefinition", "view_contact", "view_property", "view_scheduleentry")
        self.assertNotIn("press and hold first", self.client.get(reverse("pipeline_board")).content.decode())


# ---------------------------------------------------------------------------
# Insurance claim tracker (core/claims.py, core/claim_views.py)
# ---------------------------------------------------------------------------
import json as _json  # noqa: E402

from . import claims as claimmod  # noqa: E402
from .models import ClaimAmount  # noqa: E402

CLAIM_TODAY = date(2026, 10, 15)


class ClaimBase(DashboardBase):
    def claim(self, name="Pat Hayes", address="1 Main", carrier="State Farm", status="filed", **kw):
        job = self.job("claim_filed", name=name, address=address, job_type="insurance")
        return InsuranceClaim.objects.create(job=job, carrier=carrier, status=status, **kw)

    def amount(self, claim, kind, cents_, day=date(2026, 10, 1)):
        return ClaimAmount.objects.create(claim=claim, kind=kind, amount_cents=cents_, recorded_at=day)

    def insurer_check(self, claim, cents_):
        inv = Invoice.objects.create(job=claim.job, status="sent")
        return Payment.objects.create(invoice=inv, method="insurance_check", amount_cents=cents_, received_at=CLAIM_TODAY)

    def build(self, **kw):
        return claimmod.build(now=CLAIM_TODAY, **kw)

    def row(self, **kw):
        return self.build(**kw)["rows"][0]


class ClaimFiguresTests(ClaimBase):
    def fig(self, c):
        return claimmod.figures(c, list(c.amounts.all()), 0)

    def test_rcv_is_initial_plus_supplements_and_pays_minus_deductible(self):
        c = self.claim(deductible_cents=100000)
        self.amount(c, "initial_rcv", 1000000)
        self.amount(c, "initial_acv", 700000)
        self.amount(c, "supplement", 150000, date(2026, 10, 5))
        f = self.fig(c)
        self.assertEqual((f["rcv"], f["acv"], f["holdback"], f["expected"]), (1150000, 700000, 450000, 1050000))

    def test_final_rcv_replaces_the_running_total(self):
        c = self.claim()
        self.amount(c, "initial_rcv", 1000000)
        self.amount(c, "supplement", 150000)
        self.amount(c, "final_rcv", 1300000, date(2026, 10, 9))
        self.assertEqual(self.fig(c)["rcv"], 1300000)

    def test_explicit_holdback_beats_the_difference(self):
        c = self.claim()
        self.amount(c, "initial_rcv", 1000000)
        self.amount(c, "initial_acv", 700000)
        self.amount(c, "depreciation", 250000)
        self.assertEqual(self.fig(c)["holdback"], 250000)

    def test_no_amounts_means_unknown_not_zero(self):
        f = self.fig(self.claim())
        self.assertEqual((f["rcv"], f["expected"], f["to_come"]), (None, None, None))

    def test_deductible_larger_than_rcv_never_goes_negative(self):
        c = self.claim(deductible_cents=500000)
        self.amount(c, "initial_rcv", 300000)
        self.assertEqual(self.fig(c)["expected"], 0)

    def test_denied_claim_expects_nothing(self):
        c = self.claim(status="denied")
        self.amount(c, "initial_rcv", 1000000)
        self.assertEqual(self.fig(c)["to_come"], 0)

    def test_money_received_counts_only_insurance_checks(self):
        c = self.claim(deductible_cents=100000)
        self.amount(c, "initial_rcv", 1000000)
        self.insurer_check(c, 600000)
        inv = Invoice.objects.create(job=c.job, status="sent")
        Payment.objects.create(invoice=inv, method="card", amount_cents=100000, received_at=CLAIM_TODAY)   # the customer's deductible
        r = self.row()
        self.assertEqual((r["fig"]["paid"], r["fig"]["to_come"]), (600000, 300000))

    def test_overpayment_leaves_zero_to_come(self):
        c = self.claim()
        self.amount(c, "initial_rcv", 100000)
        self.insurer_check(c, 150000)
        self.assertEqual(self.row()["fig"]["to_come"], 0)


class ClaimStateTests(ClaimBase):
    def test_follow_up_states(self):
        c = self.claim()
        T = CLAIM_TODAY
        for when, want in [(None, "none"), (T - timedelta(days=1), "overdue"), (T, "today"), (T + timedelta(days=3), "soon")]:
            c.next_follow_up = when
            self.assertEqual(claimmod.follow_up_state(c, T), want)

    def test_closed_claim_has_no_follow_up_state(self):
        c = self.claim(status="closed", next_follow_up=CLAIM_TODAY - timedelta(days=5))
        self.assertEqual(claimmod.follow_up_state(c, CLAIM_TODAY), "none")

    def test_quiet_after_two_weeks_without_contact(self):
        c = self.claim(filed_on=CLAIM_TODAY - timedelta(days=30))
        self.assertTrue(claimmod.is_quiet(c, CLAIM_TODAY))
        c.last_contact_on = CLAIM_TODAY - timedelta(days=13)
        self.assertFalse(claimmod.is_quiet(c, CLAIM_TODAY))
        c.last_contact_on = CLAIM_TODAY - timedelta(days=14)
        self.assertTrue(claimmod.is_quiet(c, CLAIM_TODAY))

    def test_a_future_follow_up_stops_it_being_quiet_but_an_overdue_one_does_not(self):
        c = self.claim(filed_on=CLAIM_TODAY - timedelta(days=30), next_follow_up=CLAIM_TODAY + timedelta(days=2))
        self.assertFalse(claimmod.is_quiet(c, CLAIM_TODAY))
        c.next_follow_up = CLAIM_TODAY - timedelta(days=2)
        self.assertTrue(claimmod.is_quiet(c, CLAIM_TODAY))

    def test_closed_and_denied_claims_are_never_quiet(self):
        for st in ("closed", "denied"):
            c = self.claim(name=st, address=st, status=st, filed_on=CLAIM_TODAY - timedelta(days=90))
            self.assertFalse(claimmod.is_quiet(c, CLAIM_TODAY))


class ClaimBuildTests(ClaimBase):
    def test_groups_and_counts(self):
        self.claim(name="A", address="1", status="filed")
        self.claim(name="B", address="2", status="approved")
        self.claim(name="C", address="3", status="denied")
        self.claim(name="D", address="4", status="closed")
        self.assertEqual(len(self.build(group="open")["rows"]), 2)
        d = self.build(group="all")
        self.assertEqual(len(d["rows"]), 4)
        self.assertEqual(d["counts"], {"open": 2, "denied": 1, "closed": 1, "all": 4})
        self.assertEqual(self.build(group="nonsense")["group"], "open")

    def test_most_urgent_first(self):
        self.claim(name="Later", address="1", next_follow_up=CLAIM_TODAY + timedelta(days=5), filed_on=CLAIM_TODAY)
        self.claim(name="Overdue", address="2", next_follow_up=CLAIM_TODAY - timedelta(days=2), filed_on=CLAIM_TODAY)
        self.claim(name="Today", address="3", next_follow_up=CLAIM_TODAY, filed_on=CLAIM_TODAY)
        self.claim(name="Nothing", address="4", filed_on=CLAIM_TODAY)
        names = [r["job"].primary_contact.name for r in self.build()["rows"]]
        self.assertEqual(names, ["Overdue", "Today", "Later", "Nothing"])

    def test_carrier_and_search_filters(self):
        self.claim(name="Hayes", address="1", carrier="State Farm", claim_number="SF-1")
        self.claim(name="Lee", address="2", carrier="Allstate", claim_number="AL-9")
        self.assertEqual([r["claim"].carrier for r in self.build(carrier="allstate")["rows"]], ["Allstate"])
        self.assertEqual([r["job"].primary_contact.name for r in self.build(search="sf-1")["rows"]], ["Hayes"])
        self.assertEqual(self.build()["carriers"], ["Allstate", "State Farm"])

    def test_tiles_sum_only_open_claims(self):
        a = self.claim(name="A", address="1", deductible_cents=100000, next_follow_up=CLAIM_TODAY)
        self.amount(a, "initial_rcv", 1000000)
        self.amount(a, "initial_acv", 800000)
        self.claim(name="NoMoney", address="2")
        d = self.claim(name="D", address="3", status="denied")
        self.amount(d, "initial_rcv", 999999)
        t = self.build(group="all")["tiles"]
        self.assertEqual((t["open"], t["to_come"], t["holdback"], t["due"], t["missing"]), (2, 900000, 200000, 1, 1))

    def test_attention_counts(self):
        self.claim(name="A", address="1", next_follow_up=CLAIM_TODAY - timedelta(days=1), filed_on=CLAIM_TODAY)
        self.claim(name="B", address="2", filed_on=CLAIM_TODAY - timedelta(days=40))
        self.claim(name="C", address="3", status="closed", next_follow_up=CLAIM_TODAY - timedelta(days=1))
        self.assertEqual(claimmod.attention_counts(CLAIM_TODAY), (1, 1))


class ClaimActionTests(ClaimBase):
    def test_status_change_and_closing_clears_follow_up(self):
        c = self.claim(next_follow_up=CLAIM_TODAY, follow_up_note="Ask")
        claimmod.set_status(c.pk, "closed")
        c.refresh_from_db()
        self.assertEqual((c.status, c.next_follow_up, c.follow_up_note), ("closed", None, ""))
        with self.assertRaises(claimmod.ClaimError):
            claimmod.set_status(c.pk, "bogus")

    def test_follow_up_set_clear_and_bad_date(self):
        c = self.claim()
        claimmod.set_follow_up(c.pk, "2026-10-20", "  Ask  about   supplement ")
        c.refresh_from_db()
        self.assertEqual((c.next_follow_up, c.follow_up_note), (date(2026, 10, 20), "Ask about supplement"))
        claimmod.set_follow_up(c.pk, "", "leftover")
        c.refresh_from_db()
        self.assertEqual((c.next_follow_up, c.follow_up_note), (None, ""))
        for bad in ("tomorrow", 5, "2026-13-40"):
            with self.assertRaises(claimmod.ClaimError):
                claimmod.set_follow_up(c.pk, bad)

    def test_log_contact_updates_claim_and_adds_job_note(self):
        c = self.claim(next_follow_up=CLAIM_TODAY - timedelta(days=1))
        claimmod.log_contact(c.pk, self.boss, "Adjuster approved the supplement", "2026-10-22", "Check for the check", now=CLAIM_TODAY)
        c.refresh_from_db()
        self.assertEqual((c.last_contact_on, c.next_follow_up, c.follow_up_note), (CLAIM_TODAY, date(2026, 10, 22), "Check for the check"))
        note = Note.objects.get(job=c.job)
        self.assertEqual(note.body, "Insurance (State Farm): Adjuster approved the supplement")
        self.assertEqual(note.author, self.boss)

    def test_log_contact_without_next_date_clears_old_follow_up_and_needs_text(self):
        c = self.claim(next_follow_up=CLAIM_TODAY)
        with self.assertRaises(claimmod.ClaimError):
            claimmod.log_contact(c.pk, self.boss, "   ")
        claimmod.log_contact(c.pk, self.boss, "Left a voicemail", now=CLAIM_TODAY)
        c.refresh_from_db()
        self.assertIsNone(c.next_follow_up)

    def test_failed_contact_log_leaves_nothing_behind(self):
        c = self.claim()
        with self.assertRaises(claimmod.ClaimError):
            claimmod.log_contact(c.pk, self.boss, "x" * 600)
        self.assertFalse(Note.objects.exists())

    def test_add_amount_parses_dollars(self):
        c = self.claim()
        for text, cents_ in [("12500", 1250000), ("$12,500.50", 1250050), (" 99.999 ", 10000)]:
            _, row = claimmod.add_amount(c.pk, "supplement", text)
            self.assertEqual(row.amount_cents, cents_)
        for bad in ("", "abc", "0", "-5", "NaN", "Infinity", "9" * 15, True, None):
            with self.assertRaises(claimmod.ClaimError, msg=repr(bad)):
                claimmod.add_amount(c.pk, "supplement", bad)
        with self.assertRaises(claimmod.ClaimError):
            claimmod.add_amount(c.pk, "bogus", "5")

    def test_missing_claim_is_a_friendly_error(self):
        with self.assertRaises(claimmod.ClaimError):
            claimmod.set_status(999999, "filed")


class ClaimPageTests(ClaimBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("claims_tracker")
        self.act = reverse("claims_act")
        self.c = self.claim(name="Pat Hayes", address="1 Main", claim_number="SF-123", adjuster_name="Dana Adjuster",
                            adjuster_phone="501-555-0100", deductible_cents=100000)
        self.amount(self.c, "initial_rcv", 1000000)

    def post(self, **body):
        return self.client.post(self.act, _json.dumps({"claim": self.c.pk, **body}), content_type="application/json")

    def test_page_shows_claim_numbers_and_phone_link(self):
        html = self.client.get(self.url).content.decode()
        for want in ("Pat Hayes", "SF-123", "$10,000.00", "$9,000.00", "tel:501-555-0100", reverse("admin:core_job_change", args=[self.c.job.pk])):
            self.assertIn(want, html)

    def test_page_filters_and_empty_state(self):
        self.assertIn("No claims match", self.client.get(self.url + "?q=zzz").content.decode())
        self.assertIn("Pat Hayes", self.client.get(self.url + "?show=all&carrier=State+Farm").content.decode())
        self.assertEqual(self.client.get(self.url + "?show=%00&carrier=%00&q=%00").status_code, 200)

    def test_actions_through_the_endpoint(self):
        self.assertTrue(self.post(action="status", status="approved").json()["ok"])
        self.assertTrue(self.post(action="follow_up", date="2026-10-30", note="Call").json()["ok"])
        self.assertTrue(self.post(action="amount", kind="supplement", dollars="500").json()["ok"])
        self.assertTrue(self.post(action="contact", what="Spoke with Dana").json()["ok"])
        self.c.refresh_from_db()
        self.assertEqual(self.c.status, "approved")
        self.assertEqual(self.c.amounts.count(), 2)
        self.assertEqual(Note.objects.filter(job=self.c.job).count(), 1)

    def test_bad_requests_get_clear_errors_not_crashes(self):
        for body in ({"action": "nope"}, {"action": "status", "status": "x"}, {"action": "amount", "kind": "supplement", "dollars": "x"}):
            r = self.post(**body)
            self.assertEqual(r.status_code, 400)
            self.assertFalse(r.json()["ok"])
        for raw in ("not json", "[]", '{"claim": "1", "action": "status"}', '{"claim": true, "action": "status"}'):
            self.assertEqual(self.client.post(self.act, raw, content_type="application/json").status_code, 400)
        self.assertEqual(self.client.get(self.act).status_code, 405)

    def test_viewers_see_the_page_but_cannot_change_anything(self):
        self.limited_user("view_insuranceclaim", "view_job", "view_contact", "view_property")
        html = self.client.get(self.url).content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertNotIn("Log a call", html)
        self.assertNotIn("<details", html)
        self.assertEqual(self.post(action="status", status="closed").status_code, 403)
        self.c.refresh_from_db()
        self.assertEqual(self.c.status, "filed")

    def test_editors_without_note_or_amount_permission_are_stopped_per_action(self):
        self.limited_user("view_insuranceclaim", "change_insuranceclaim", "view_job", "view_contact", "view_property")
        html = self.client.get(self.url).content.decode()
        self.assertNotIn("Log a call", html)
        self.assertNotIn("Add amount", html)
        self.assertEqual(self.post(action="contact", what="hi").status_code, 403)
        self.assertEqual(self.post(action="amount", kind="supplement", dollars="5").status_code, 403)
        self.assertTrue(self.post(action="follow_up", date="2026-10-30").json()["ok"])

    def test_people_without_claim_access_get_403_and_no_sidebar_entry(self):
        self.limited_user("view_job")
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post(action="status", status="closed").status_code, 403)

    def test_anonymous_goes_to_sign_in(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(self.client.post(self.act, "{}", content_type="application/json").status_code, 302)

    def test_dashboard_lists_due_follow_ups(self):
        InsuranceClaim.objects.filter(pk=self.c.pk).update(next_follow_up=timezone.localdate() - timedelta(days=1))
        html = self.client.get(reverse("admin:index")).content.decode()
        self.assertIn("follow-up", html)
        self.assertIn(self.url, html)

    def test_sidebar_links_to_the_new_page(self):
        self.assertIn(f'href="{self.url}"', self.client.get(self.url).content.decode())

    def test_roles_office_and_sales_may_edit_pm_may_only_view(self):
        from . import roles
        self.assertIn(("core", "change_insuranceclaim"), roles.codenames("office"))
        self.assertIn(("core", "add_claimamount"), roles.codenames("sales"))
        self.assertIn(("core", "view_insuranceclaim"), roles.codenames("pm"))
        self.assertNotIn(("core", "change_insuranceclaim"), roles.codenames("pm"))


# ---------------------------------------------------------------------------
# Housecall Pro import (core/hcp_import.py, core/hcp_views.py)
# ---------------------------------------------------------------------------
import csv as _csv  # noqa: E402
import io as _io  # noqa: E402

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.test import override_settings  # noqa: E402

from . import hcp_import as hcp  # noqa: E402
from .models import HcpImport  # noqa: E402

CUST_COLS = ["First Name", "Last Name", "Display Name", "Mobile Number", "Home Number", "Email", "Company", "Tags", "Notes", "ID",
             "Customer Type", "Customer notifications enabled", "Lead Source", "Customer created at", "Do Not Service",
             "Address_1 Street Line 1", "Address_1 Street Line 2", "Address_1 City", "Address_1 State", "Address_1 Postal Code", "Address_1 Notes",
             "Address_2 Street Line 1", "Address_2 Street Line 2", "Address_2 City", "Address_2 State", "Address_2 Postal Code", "Address_2 Notes"]
JOB_COLS = ["Job #", "Customer name", "Job description", "Job status", "Address", "Job created date", "Job scheduled start date",
            "Assigned employees", "Job amount", "Due amount"]


def csv_text(cols, rows):
    out = _io.StringIO()
    w = _csv.writer(out)
    w.writerow(cols)
    for r in rows:
        d = dict(r)
        w.writerow([d.get(c, "") for c in cols])
    return out.getvalue()


def cust(id_, first, last, **kw):
    base = {"ID": id_, "First Name": first, "Last Name": last, "Display Name": f"{first} {last}", "Mobile Number": "5015550101",
            "Customer Type": "homeowner", "Customer notifications enabled": "true", "Customer created at": "2021-03-01T10:00:00Z",
            "Address_1 Street Line 1": "12 Oak St", "Address_1 City": "Little Rock", "Address_1 State": "AR", "Address_1 Postal Code": "72205"}
    base.update(kw)
    return base


def hjob(num, name, status="Completed", amount="$1000.00", due="$0.00", address="12 Oak St, Little Rock, AR 72205", **kw):
    base = {"Job #": f'="{num}"', "Customer name": name, "Job description": "Repair 2021.01.01", "Job status": status, "Address": address,
            "Job created date": "2021-03-02T09:00:00-06:00", "Job scheduled start date": "2021-03-03T08:00:00-06:00",
            "Assigned employees": "", "Job amount": amount, "Due amount": due}
    base.update(kw)
    return base


def stream(text):
    return _io.StringIO(text)


class HcpBase(DashboardBase):
    def setUp(self):
        super().setUp()
        for key in ("in_progress",):
            StageDefinition.objects.create(key=key, label=key, applies_to="both", sort_order=50)

    def plan(self, customers, jobs):
        return hcp.make_plan(hcp.parse_customers(stream(csv_text(CUST_COLS, customers))), hcp.parse_jobs(stream(csv_text(JOB_COLS, jobs))))

    def imp(self, customers, jobs):
        return hcp.build_import(self.boss, stream(csv_text(CUST_COLS, customers)), stream(csv_text(JOB_COLS, jobs)))

    def run_import(self, customers, jobs):
        imp = self.imp(customers, jobs)
        with override_settings(HCP_IMPORT_SYNC=True):
            self.assertEqual(hcp.start(imp.pk), "")
        imp.refresh_from_db()
        return imp


class HcpParseTests(HcpBase):
    def test_job_number_formula_wrapper_is_removed(self):
        self.assertEqual(hcp.job_number('="18-1"'), "18-1")
        self.assertEqual(hcp.job_number("49"), "49")
        self.assertEqual(hcp.job_number(' ="29000871-5" '), "29000871-5")

    def test_money_phone_and_address_helpers(self):
        self.assertEqual(hcp.cents("$1,987.96"), (198796, True))
        self.assertEqual(hcp.cents(""), (0, True))
        self.assertEqual(hcp.cents("abc"), (0, False))
        self.assertEqual(hcp.cents("NaN"), (0, False))
        self.assertEqual(hcp.phone("(501) 555-0101"), "501-555-0101")
        self.assertEqual(hcp.phone("15015550101"), "501-555-0101")
        self.assertEqual(hcp.split_address("2609 Shenandoah Valley Dr, Little Rock, AR 72212"), ("2609 Shenandoah Valley Dr", "Little Rock", "AR", "72212"))
        self.assertEqual(hcp.split_address("Apt 2, 5 Elm St, Conway, AR 72032")[0], "Apt 2, 5 Elm St")
        self.assertEqual(hcp.split_address("somewhere odd"), ("somewhere odd", "", "", ""))

    def test_names_flip_and_business_uses_company(self):
        self.assertEqual(hcp.person_name("", "", "Smith, Jo"), "Jo Smith")
        self.assertEqual(hcp.person_name("Jo", "Smith", "x"), "Jo Smith")
        self.assertEqual(hcp.person_name("Jo", "Smith", "x", "Acme Roofing", True), "Acme Roofing")
        self.assertEqual(hcp.drop_date_suffix("AB Jones 2018.12"), "AB Jones")

    def test_wrong_file_gets_a_clear_message(self):
        with self.assertRaises(hcp.ImportFileError) as e:
            hcp.parse_customers(stream(csv_text(JOB_COLS, [hjob(1, "x")])))
        self.assertIn("customer export", str(e.exception))
        with self.assertRaises(hcp.ImportFileError):
            hcp.parse_jobs(stream(csv_text(CUST_COLS, [cust("1", "A", "B")])))
        with self.assertRaises(hcp.ImportFileError):
            hcp.parse_jobs(stream(""))

    def test_blank_rows_are_ignored_and_control_characters_stripped(self):
        text = csv_text(JOB_COLS, [hjob(1, "Pat\x00 Hayes")]) + ",,,,,,,,,\n"
        jobs = hcp.parse_jobs(stream(text))
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["customer"], "Pat Hayes")


class HcpPlanTests(HcpBase):
    def test_zero_dollar_finished_jobs_are_left_out_but_open_ones_stay(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [
            hjob(1, "Pat Hayes", amount="$0.00"), hjob(2, "Pat Hayes", amount="$500.00"),
            hjob(3, "Pat Hayes", status="Scheduled", amount="$0.00"), hjob(4, "Pat Hayes", status="Needs scheduling", amount="$0.00")])
        self.assertEqual([j["n"] for j in p["jobs"]], ["2", "3", "4"])
        self.assertEqual(p["counts"]["jobs_skipped_zero"], 1)
        self.assertEqual([j["s"] for j in p["jobs"]], ["paid", "scheduled", "contracted"])

    def test_finished_jobs_are_paid_with_dates_and_open_jobs_have_no_completed_date(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes"), hjob(2, "Pat Hayes", status="In progress")])
        done, live = p["jobs"]
        self.assertEqual((done["s"], done["dn"], done["cr"][:10], done["st"]), ("paid", "2021-03-03", "2021-03-02", ""))
        self.assertEqual((live["s"], live["dn"]), ("in_progress", ""))

    def test_job_matches_customer_by_name_in_any_order_and_adds_new_address(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [hjob(1, "Hayes, Pat"), hjob(2, "pat hayes", address="99 Elm St, Conway, AR 72032")])
        self.assertEqual(len(p["customers"]), 1)
        c = p["customers"][0]
        self.assertEqual([a["s"] for a in c["pr"]], ["12 Oak St", "99 Elm St"])
        self.assertEqual([j["p"] for j in p["jobs"]], [0, 1])

    def test_same_name_customers_are_split_by_street(self):
        p = self.plan([cust("1", "Pat", "Hayes"), cust("2", "Pat", "Hayes", **{"Address_1 Street Line 1": "5 Pine Dr"})],
                      [hjob(1, "Pat Hayes", address="5 Pine Dr, Little Rock, AR 72205")])
        self.assertEqual(p["jobs"][0]["c"], 1)
        self.assertEqual(p["problems"]["ambiguous"], 0)
        p = self.plan([cust("1", "Pat", "Hayes"), cust("2", "Pat", "Hayes", **{"Address_1 Street Line 1": "5 Pine Dr"})],
                      [hjob(1, "Pat Hayes", address="77 Nowhere Rd, Little Rock, AR 72205")])
        self.assertEqual(p["problems"]["ambiguous"], 1)

    def test_people_only_on_old_jobs_become_name_and_address_customers_once(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [hjob(1, "Old Timer 2018.12", address="1 Elm, Conway, AR 72032"),
                                                     hjob(2, "Old Timer 2018.12", address="1 Elm, Conway, AR 72032"),
                                                     hjob(3, "Old Timer 2018.12", address="2 Elm, Conway, AR 72032")])
        derived = [c for c in p["customers"] if c["derived"]]
        self.assertEqual(len(derived), 2)
        self.assertEqual(derived[0]["name"], "Old Timer")
        self.assertEqual((derived[0]["ph"], derived[0]["em"]), ("", ""))
        self.assertEqual(p["counts"]["customers_from_jobs"], 2)

    def test_street_alone_never_matches_a_different_person(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [hjob(1, "Someone Else", address="12 Oak St, Little Rock, AR 72205")])
        self.assertTrue(p["customers"][1]["derived"])

    def test_duplicate_job_numbers_each_get_their_own_id(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [hjob(49, "Pat Hayes"), hjob(49, "Pat Hayes", **{"Job created date": "2021-05-05T09:00:00-05:00"}),
                                                     hjob(49, "Pat Hayes", **{"Job created date": "2021-05-05T10:00:00-05:00"})])
        ids = [j["h"] for j in p["jobs"]]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(ids[0], "49")
        self.assertEqual(p["problems"]["duplicate_numbers"], ["49"])

    def test_commercial_and_repair_job_types(self):
        p = self.plan([cust("1", "Pat", "Hayes", Tags="'Arkansas- Commercial'"), cust("2", "Lee", "Park")],
                      [hjob(1, "Pat Hayes"), hjob(2, "Lee Park", **{"Job description": "Re-roof"}), hjob(3, "Lee Park", **{"Job description": "PMP 2020"})])
        self.assertEqual([j["t"] for j in p["jobs"]], ["commercial", "retail", "repair"])

    def test_customer_cleanups_notifications_phone_email_and_unknown_status(self):
        p = self.plan([cust("1", "Pat", "Hayes", **{"Customer notifications enabled": "false", "Email": "not an email", "Mobile Number": "12345",
                                                      "Do Not Service": "true"})],
                      [hjob(1, "Pat Hayes", status="Archived")])
        c = p["customers"][0]
        self.assertTrue(c["oo"])
        self.assertEqual(c["em"], "")
        self.assertEqual((p["problems"]["bad_email"], p["problems"]["bad_phone"]), (1, 1))
        self.assertEqual(p["problems"]["unknown_status"], {"Archived": 1})
        self.assertEqual(p["jobs"], [])

    def test_a_job_without_an_address_uses_the_customers_first_address(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes", address="")])
        self.assertEqual((p["jobs"][0]["p"], p["problems"]["no_address_job"]), (0, 1))

    def test_plan_is_json_safe(self):
        import json
        json.dumps(self.plan([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes"), hjob(2, "Nobody Known")]))


class HcpRunTests(HcpBase):
    def test_import_creates_customers_addresses_jobs_notes_and_keeps_dates(self):
        c = cust("100", "Pat", "Hayes", Email="pat@example.com", Notes="Gate code 1234", **{"Address_1 Notes": "Dog in back", "Lead Source": "Referral"})
        imp = self.run_import([c], [hjob(7, "Pat Hayes", amount="$1,987.96", due="$250.00")])
        self.assertEqual(imp.status, "done")
        self.assertEqual(imp.payload, {})
        contact = Contact.objects.get(hcp_id="100")
        self.assertEqual((contact.name, contact.phone, contact.email, contact.source, contact.preferred_contact), ("Pat Hayes", "501-555-0101", "pat@example.com", "Referral", "sms"))
        self.assertEqual(contact.created_at.year, 2021)
        prop = Property.objects.get(contact=contact)
        self.assertEqual((prop.address, prop.city, prop.state, prop.zip_code), ("12 Oak St", "Little Rock", "AR", "72205"))
        self.assertIn("Dog in back", prop.notes)
        self.assertIn("From Housecall Pro: Gate code 1234", prop.notes)
        job = Job.objects.get(hcp_id="7")
        self.assertEqual((job.contract_total_cents, job.stage.key, job.site, job.primary_contact), (198796, "paid", prop, contact))
        self.assertEqual((job.sold_at, job.completed_at, job.created_at.year), (date(2021, 3, 2), date(2021, 3, 3), 2021))
        self.assertEqual(job.job_number, "7")                  # the Housecall Pro number
        note = job.notes.get()
        self.assertIn("job #7", note.body)
        self.assertIn("Balance due when imported: $250.00", note.body)
        self.assertEqual(imp.result["customers_created"], 1)

    def test_running_it_again_creates_nothing_new(self):
        customers, jobs = [cust("100", "Pat", "Hayes")], [hjob(7, "Pat Hayes"), hjob(8, "Old Name")]
        self.run_import(customers, jobs)
        counts = (Contact.objects.count(), Property.objects.count(), Job.objects.count(), Note.objects.count())
        imp = self.run_import(customers, jobs)
        self.assertEqual((Contact.objects.count(), Property.objects.count(), Job.objects.count(), Note.objects.count()), counts)
        self.assertEqual(imp.summary["customers_new"], 0)
        self.assertEqual(imp.summary["jobs_new"], 0)
        self.assertEqual(imp.result["jobs_existing"], 2)

    def test_existing_customer_with_same_mobile_is_linked_not_duplicated(self):
        mine = Contact.objects.create(name="Patricia H", phone="501-555-0101")
        imp = self.run_import([cust("100", "Pat", "Hayes")], [hjob(7, "Pat Hayes")])
        self.assertEqual(Contact.objects.filter(phone="501-555-0101").count(), 1)
        mine.refresh_from_db()
        self.assertEqual((mine.hcp_id, mine.name), ("100", "Patricia H"))
        self.assertEqual(Job.objects.get(hcp_id="7").primary_contact, mine)
        self.assertEqual(imp.result["customers_linked"], 1)
        self.assertEqual(imp.summary["customers_linked"], 1)

    def test_future_open_visits_go_on_the_schedule_with_matching_employees_only(self):
        Employee.objects.create(name="Miguel Diaz", role="laborer")
        future = (timezone.now() + timedelta(days=5)).replace(microsecond=0).isoformat()
        past = (timezone.now() - timedelta(days=5)).replace(microsecond=0).isoformat()
        imp = self.run_import([cust("100", "Pat", "Hayes")], [
            hjob(1, "Pat Hayes", status="Scheduled", **{"Job scheduled start date": future, "Assigned employees": "Miguel Diaz, Ghost Person"}),
            hjob(2, "Pat Hayes", status="Scheduled", **{"Job scheduled start date": past}),
            hjob(3, "Pat Hayes", status="Needs scheduling", **{"Job scheduled start date": ""})])
        self.assertEqual(ScheduleEntry.objects.count(), 1)
        v = ScheduleEntry.objects.get()
        self.assertEqual(v.job.hcp_id, "1")
        self.assertEqual(v.ends_at - v.starts_at, timedelta(hours=4))
        self.assertEqual(list(v.employees.values_list("name", flat=True)), ["Miguel Diaz"])
        self.assertEqual((imp.summary["visits"], imp.summary["past_open"]), (1, 1))
        self.assertEqual(imp.summary["unmatched_employees"], {"Ghost Person": 1})
        self.assertEqual(Job.objects.get(hcp_id="3").stage.key, "contracted")
        self.assertIsNone(Job.objects.get(hcp_id="1").completed_at)

    def test_opted_out_do_not_service_and_no_review_are_carried_over(self):
        today = timezone.localdate()
        recent = (timezone.now() - timedelta(days=10)).replace(microsecond=0).isoformat()
        self.run_import([cust("100", "Pat", "Hayes", Tags="'No Review'", **{"Customer notifications enabled": "false", "Do Not Service": "true"})],
                        [hjob(1, "Pat Hayes", **{"Job scheduled start date": recent})])
        self.assertTrue(Contact.objects.get(hcp_id="100").sms_opt_out)
        self.assertIn("DO NOT SERVICE", Property.objects.get().notes)
        self.assertEqual(ReviewRequest.objects.get().status, "skipped")

    def test_imported_jobs_stay_off_the_pipeline_and_out_of_profit(self):
        self.run_import([cust("100", "Pat", "Hayes")], [hjob(1, "Pat Hayes", status="Scheduled", amount="$900.00")])
        self.run_import([cust("101", "Lee", "Park", **{"Mobile Number": "5015550102", "Address_1 Street Line 1": "1 A St"})], [hjob(2, "Lee Park", address="1 A St, Little Rock, AR 72205")])
        done = Job.objects.get(hcp_id="2")
        board = pl.build_pipeline()
        on_board = [card.job.pk for col in board.columns for card in col.cards]
        self.assertIn(Job.objects.get(hcp_id="1").pk, on_board)            # the open job is there...
        self.assertNotIn(done.pk, on_board)                                 # ...finished history is not
        self.assertNotIn(done.pk, [r["job"].pk for r in profitmod.build({"period": "all"}, today=timezone.localdate())["rows"]])

    def test_failure_can_be_resumed_without_duplicates(self):
        imp = self.imp([cust("1", "A", "One", **{"Mobile Number": "5015550001", "Address_1 Street Line 1": "1 A"}),
                        cust("2", "B", "Two", **{"Mobile Number": "5015550002", "Address_1 Street Line 1": "2 B"})],
                       [hjob(1, "A One", address="1 A, X, AR 72205"), hjob(2, "B Two", address="2 B, X, AR 72205")])
        calls = {"n": 0}
        real = hcp._batch

        def flaky(rows, *a, **kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("boom")
            return real(rows, *a, **kw)

        with override_settings(HCP_IMPORT_SYNC=True):
            hcp.HcpImport.objects.filter(pk=imp.pk).update(total_steps=2)
            old = hcp.BATCH
            try:
                hcp._batch = flaky
                hcp.run(imp.pk, batch=1)
            finally:
                hcp._batch = real
            imp.refresh_from_db()
            self.assertEqual(imp.status, "failed")
            self.assertIn("boom", imp.message)
            self.assertEqual(Contact.objects.exclude(hcp_id="").count(), 1)
            self.assertEqual(hcp.start(imp.pk), "")
        imp.refresh_from_db()
        self.assertEqual(imp.status, "done")
        self.assertEqual((Contact.objects.exclude(hcp_id="").count(), Job.objects.exclude(hcp_id="").count()), (2, 2))

    def test_plan_is_stored_compressed_and_round_trips(self):
        imp = self.imp([cust("1", "A", "One")], [hjob(1, "A One")])
        self.assertEqual(list(imp.payload), ["gz"])
        plan = hcp.unpack(imp.payload)
        self.assertEqual((plan["customers"][0]["name"], plan["jobs"][0]["h"]), ("A One", "1"))
        self.assertEqual(hcp.unpack({"customers": []}), {"customers": []})          # older, uncompressed plans still work

    def test_a_dropped_database_connection_is_retried_without_double_counting(self):
        from django.db import OperationalError
        imp = self.imp([cust("1", "A", "One")], [hjob(1, "A One")])
        real, calls = hcp._batch, {"n": 0}

        def flaky(rows, customers, by_customer, stages, employees, linked, now, totals):
            calls["n"] += 1
            if calls["n"] == 1:
                totals["jobs_created"] += 99
                raise OperationalError("SSL error: unexpected eof while reading")
            return real(rows, customers, by_customer, stages, employees, linked, now, totals)

        from unittest import mock
        with override_settings(HCP_IMPORT_SYNC=True), mock.patch.object(hcp, "_batch", flaky), mock.patch.object(hcp.time, "sleep"):
            self.assertEqual(hcp.start(imp.pk), "")
        imp.refresh_from_db()
        self.assertEqual((imp.status, calls["n"], imp.result["jobs_created"]), ("done", 2, 1))

    def test_missing_stage_blocks_the_start(self):
        StageDefinition.objects.filter(key="in_progress").delete()
        imp = self.imp([cust("1", "A", "One")], [hjob(1, "A One", status="In progress")])
        self.assertIn("in_progress", imp.summary["missing_stages"])
        self.assertIn("stages are missing", hcp.start(imp.pk))
        imp.refresh_from_db()
        self.assertEqual(imp.status, "preview")

    def test_discard_deletes_the_uploaded_data(self):
        imp = self.imp([cust("1", "A", "One")], [hjob(1, "A One")])
        hcp.discard(imp.pk)
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.payload), ("discarded", {}))
        self.assertEqual(Contact.objects.exclude(hcp_id="").count(), 0)

    def test_only_one_import_runs_at_a_time(self):
        a = self.imp([cust("1", "A", "One")], [hjob(1, "A One")])
        b = self.imp([cust("2", "B", "Two")], [hjob(2, "B Two")])
        HcpImport.objects.filter(pk=a.pk).update(status="running", heartbeat=timezone.now())
        self.assertIn("still running", hcp.start(b.pk))
        HcpImport.objects.filter(pk=a.pk).update(heartbeat=timezone.now() - timedelta(minutes=10))
        with override_settings(HCP_IMPORT_SYNC=True):
            self.assertEqual(hcp.start(b.pk), "")

    def test_very_long_values_are_trimmed_not_crashing(self):
        long = "x" * 500
        self.run_import([cust("1", long, "Z", **{"Address_1 Street Line 1": long, "Address_1 City": long, "Lead Source": long})],
                        [hjob(1, f"{long} Z", address=f"{long}, {long}, AR 72205")])
        self.assertEqual(Contact.objects.exclude(hcp_id="").count(), 1)
        self.assertLessEqual(len(Property.objects.get().address), 200)


class HcpPageTests(HcpBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("hcp_import")

    def upload(self, customers, jobs, **kw):
        return self.client.post(self.url, {
            "customers": SimpleUploadedFile("c.csv", csv_text(CUST_COLS, customers).encode("utf-8-sig"), content_type="text/csv"),
            "jobs": SimpleUploadedFile("j.csv", csv_text(JOB_COLS, jobs).encode("utf-8"), content_type="text/csv")}, **kw)

    def test_upload_leads_to_a_review_page_that_creates_nothing(self):
        r = self.upload([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes"), hjob(2, "Pat Hayes", amount="$0.00")])
        imp = HcpImport.objects.get()
        self.assertRedirects(r, reverse("hcp_review", args=[imp.pk]), fetch_redirect_response=False)
        html = self.client.get(reverse("hcp_review", args=[imp.pk])).content.decode()
        self.assertIn("Nothing has been created yet", html)
        self.assertIn("Import everything above", html)
        self.assertEqual(Contact.objects.exclude(hcp_id="").count(), 0)

    def test_wrong_files_are_explained_not_crashed(self):
        r = self.client.post(self.url, {"customers": SimpleUploadedFile("c.csv", csv_text(JOB_COLS, [hjob(1, "x")]).encode()),
                                         "jobs": SimpleUploadedFile("j.csv", csv_text(JOB_COLS, [hjob(1, "x")]).encode())}, follow=True)
        self.assertIn("doesn&#x27;t look like the customer export", r.content.decode())
        r = self.client.post(self.url, {}, follow=True)
        self.assertIn("Choose both files", r.content.decode())
        r = self.client.post(self.url, {"customers": SimpleUploadedFile("c.csv", b"\xff\xfe\x00bad"), "jobs": SimpleUploadedFile("j.csv", b"\xff\xfe")}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(HcpImport.objects.count(), 0)

    def test_an_unexpected_failure_shows_a_message_not_a_server_error(self):
        from unittest import mock
        with mock.patch.object(hcp, "build_import", side_effect=RuntimeError("disk full")), self.assertLogs("core.hcp_views", "ERROR"):
            r = self.upload([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes")], follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Something went wrong while reading the files (RuntimeError: disk full)", r.content.decode())
        self.assertEqual(HcpImport.objects.count(), 0)

    def test_start_and_status_and_done_page(self):
        self.upload([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes")])
        imp = HcpImport.objects.get()
        with override_settings(HCP_IMPORT_SYNC=True):
            self.client.post(reverse("hcp_act", args=[imp.pk]), {"action": "start"})
        data = self.client.get(reverse("hcp_status", args=[imp.pk])).json()
        self.assertEqual((data["status"], data["done"], data["total"]), ("done", 1, 1))
        html = self.client.get(reverse("hcp_review", args=[imp.pk])).content.decode()
        self.assertIn("Finished", html)
        self.assertIn("New customers", html)

    def test_discard_through_the_page(self):
        self.upload([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes")])
        imp = HcpImport.objects.get()
        r = self.client.post(reverse("hcp_act", args=[imp.pk]), {"action": "discard"})
        self.assertRedirects(r, self.url, fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("hcp_review", args=[imp.pk])).status_code, 404)

    def test_only_the_owner_can_use_it(self):
        self.upload([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes")])
        imp = HcpImport.objects.get()
        self.limited_user("view_job", "add_job", "add_contact")          # cannot delete jobs, so not an owner-level login
        for url in (self.url, reverse("hcp_review", args=[imp.pk]), reverse("hcp_status", args=[imp.pk])):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(reverse("hcp_act", args=[imp.pk]), {"action": "start"}).status_code, 403)
        self.assertEqual(self.client.post(self.url, {}).status_code, 403)

    def test_get_on_the_action_url_is_refused_and_anonymous_redirects(self):
        self.upload([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes")])
        imp = HcpImport.objects.get()
        self.assertEqual(self.client.get(reverse("hcp_act", args=[imp.pk])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_sidebar_entry_is_owner_only(self):
        self.assertIn(self.url, self.client.get(reverse("admin:index")).content.decode())
        from . import roles
        self.assertTrue(roles.may_hcp_import(self.boss))
        for role in ("sales", "pm", "dispatcher"):
            self.assertNotIn(("core", "delete_job"), roles.codenames(role))


class HcpPeopleTests(HcpBase):
    def jobs_csv(self, rows):
        return csv_text(JOB_COLS, rows)

    def future(self, days=5):
        return (timezone.now() + timedelta(days=days)).replace(microsecond=0).isoformat()

    def imported_visit(self, employees="Miguel Diaz, Cody Davis", num=1):
        """Import one open job with a future visit, with nobody in the CRM yet."""
        rows = [hjob(num, "Pat Hayes", status="Scheduled", **{"Job scheduled start date": self.future(), "Assigned employees": employees})]
        self.run_import([cust("100", "Pat", "Hayes")], rows)
        return rows

    def test_names_are_counted_and_old_ones_are_unticked_by_default(self):
        old = hjob(1, "Pat Hayes", **{"Assigned employees": "Retired Rick", "Job scheduled start date": "2021-03-03T08:00:00-06:00"})
        new = hjob(2, "Pat Hayes", **{"Assigned employees": "Miguel Diaz, Cody Davis", "Job scheduled start date": (timezone.now() - timedelta(days=10)).isoformat()})
        new2 = hjob(3, "Pat Hayes", **{"Assigned employees": "Miguel Diaz", "Job scheduled start date": (timezone.now() - timedelta(days=20)).isoformat()})
        plan = hcp.plan_people(hcp.parse_jobs(stream(self.jobs_csv([old, new, new2]))))
        by = {n["n"]: n for n in plan["names"]}
        self.assertEqual([n["n"] for n in plan["names"]][0], "Miguel Diaz")
        self.assertEqual((by["Miguel Diaz"]["jobs"], by["Miguel Diaz"]["recent"], by["Retired Rick"]["recent"]), (2, True, False))

    def test_adds_chosen_people_and_fills_only_empty_future_visits(self):
        self.imported_visit()
        self.assertEqual(ScheduleEntry.objects.get().employees.count(), 0)
        imp = hcp.build_people(self.boss, stream(self.jobs_csv([hjob(1, "Pat Hayes", status="Scheduled", **{
            "Job scheduled start date": self.future(), "Assigned employees": "Miguel Diaz, Cody Davis"})])))
        self.assertEqual((imp.summary["visits_waiting"], imp.summary["visits_in_file"]), (1, 1))
        result = hcp.apply_people(imp.pk, {"Miguel Diaz": "crew_lead", "Cody Davis": "laborer"})
        self.assertEqual((result["people_added"], result["visits_filled"]), (2, 1))
        self.assertEqual(Employee.objects.get(name="Miguel Diaz").role, "crew_lead")
        self.assertEqual(sorted(ScheduleEntry.objects.get().employees.values_list("name", flat=True)), ["Cody Davis", "Miguel Diaz"])
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.payload), ("done", {}))

    def test_unticked_people_are_not_added_and_existing_ones_not_duplicated(self):
        Employee.objects.create(name="miguel diaz", role="owner")
        self.imported_visit()
        imp = hcp.build_people(self.boss, stream(self.jobs_csv([hjob(1, "Pat Hayes", status="Scheduled", **{
            "Job scheduled start date": self.future(), "Assigned employees": "Miguel Diaz, Cody Davis"})])))
        self.assertEqual({n["n"]: n["exists"] for n in imp.summary["names"]}, {"Miguel Diaz": True, "Cody Davis": False})
        result = hcp.apply_people(imp.pk, {"Miguel Diaz": "laborer"})
        self.assertEqual((result["people_added"], result["people_existing"]), (0, 1))
        self.assertEqual(Employee.objects.filter(name__iexact="miguel diaz").count(), 1)
        self.assertFalse(Employee.objects.filter(name="Cody Davis").exists())
        self.assertEqual(list(ScheduleEntry.objects.get().employees.values_list("name", flat=True)), ["miguel diaz"])

    def test_visits_that_already_have_people_or_a_crew_are_left_alone(self):
        self.imported_visit()
        v = ScheduleEntry.objects.get()
        v.assigned_crew = Crew.objects.create(name="Crew A")
        v.save()
        imp = hcp.build_people(self.boss, stream(self.jobs_csv([hjob(1, "Pat Hayes", status="Scheduled", **{
            "Job scheduled start date": self.future(), "Assigned employees": "Miguel Diaz"})])))
        self.assertEqual(imp.summary["visits_waiting"], 0)
        self.assertEqual(hcp.apply_people(imp.pk, {"Miguel Diaz": "laborer"})["visits_filled"], 0)

    def test_duplicate_job_numbers_still_find_the_right_visit(self):
        rows = [hjob(7, "Pat Hayes", status="Scheduled", **{"Job scheduled start date": self.future(3), "Assigned employees": "Ann One"}),
                hjob(7, "Pat Hayes", status="Scheduled", **{"Job scheduled start date": self.future(4), "Assigned employees": "Bob Two",
                                                            "Job created date": "2021-05-05T09:00:00-05:00"})]
        self.run_import([cust("100", "Pat", "Hayes")], rows)
        imp = hcp.build_people(self.boss, stream(self.jobs_csv(rows)))
        hcp.apply_people(imp.pk, {"Ann One": "laborer", "Bob Two": "laborer"})
        got = {e.job.hcp_id: list(e.employees.values_list("name", flat=True)) for e in ScheduleEntry.objects.select_related("job")}
        self.assertEqual(sorted(got.values()), [["Ann One"], ["Bob Two"]])

    def test_a_bad_role_or_reused_upload_is_refused(self):
        self.imported_visit()
        imp = hcp.build_people(self.boss, stream(self.jobs_csv([hjob(1, "Pat Hayes", status="Scheduled", **{
            "Job scheduled start date": self.future(), "Assigned employees": "Miguel Diaz"})])))
        with self.assertRaises(hcp.ImportFileError):
            hcp.apply_people(imp.pk, {"Miguel Diaz": "emperor"})
        self.assertFalse(Employee.objects.filter(name="Miguel Diaz").exists())
        hcp.apply_people(imp.pk, {"Miguel Diaz": "laborer"})
        with self.assertRaises(hcp.ImportFileError):
            hcp.apply_people(imp.pk, {"Miguel Diaz": "laborer"})

    def test_file_without_employee_names_is_explained(self):
        with self.assertRaises(hcp.ImportFileError):
            hcp.build_people(self.boss, stream(self.jobs_csv([hjob(1, "Pat Hayes")])))

    def test_pages_end_to_end(self):
        self.imported_visit()
        url = reverse("hcp_people")
        self.assertEqual(self.client.get(url).status_code, 200)
        r = self.client.post(url, {"jobs": SimpleUploadedFile("j.csv", self.jobs_csv([hjob(1, "Pat Hayes", status="Scheduled", **{
            "Job scheduled start date": self.future(), "Assigned employees": "Miguel Diaz, Cody Davis"})]).encode())})
        imp = HcpImport.objects.latest("pk")
        self.assertRedirects(r, reverse("hcp_people_review", args=[imp.pk]), fetch_redirect_response=False)
        html = self.client.get(reverse("hcp_people_review", args=[imp.pk])).content.decode()
        self.assertIn("Miguel Diaz", html)
        self.assertIn("Nothing has been changed yet", html)
        self.client.post(reverse("hcp_people_review", args=[imp.pk]), {"add_0": "on", "role_0": "crew_lead", "add_1": "on", "role_1": "laborer", "action": "apply"})
        self.assertEqual(Employee.objects.filter(name__in=["Miguel Diaz", "Cody Davis"]).count(), 2)
        self.assertIn("Employees added", self.client.get(reverse("hcp_people_review", args=[imp.pk])).content.decode())
        self.assertEqual(self.client.post(reverse("hcp_people_review", args=[imp.pk]), {"add_0": "on", "action": "apply"}, follow=True).status_code, 200)
        self.assertEqual(Employee.objects.filter(name__in=["Miguel Diaz", "Cody Davis"]).count(), 2)

    def test_wrong_file_and_permissions(self):
        r = self.client.post(reverse("hcp_people"), {"jobs": SimpleUploadedFile("c.csv", csv_text(CUST_COLS, [cust("1", "A", "B")]).encode())}, follow=True)
        self.assertIn("job export", r.content.decode())
        self.limited_user("view_job", "add_job", "add_contact")
        self.assertEqual(self.client.get(reverse("hcp_people")).status_code, 403)

    def test_main_import_pages_do_not_mix_up_with_people_uploads(self):
        self.imported_visit()
        imp = hcp.build_people(self.boss, stream(self.jobs_csv([hjob(1, "Pat Hayes", status="Scheduled", **{
            "Job scheduled start date": self.future(), "Assigned employees": "Miguel Diaz"})])))
        self.assertRedirects(self.client.get(reverse("hcp_review", args=[imp.pk])), reverse("hcp_people_review", args=[imp.pk]), fetch_redirect_response=False)
        self.assertIn("adding people", hcp.start(imp.pk))


# --------------------------------------------------------------------------
# Match visits to crews
# --------------------------------------------------------------------------
from . import crew_match as cm  # noqa: E402
from .models import Crew  # noqa: E402


class CrewMatchTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        BrandSettings.objects.update_or_create(pk=1, defaults={"auto_crew_match": False})     # these test the manual page
        self.client.force_login(self.boss)
        self.a, self.b, self.c, self.d = (Employee.objects.create(name=n, role="roofer") for n in ("Ann", "Bo", "Cy", "Di"))
        self.crew = Crew.objects.create(name="Alpha", lead=self.a)
        self.crew.members.set([self.b])
        self.j = self.job()
        self.soon = timezone.now() + timedelta(days=3)
        self.past = timezone.now() - timedelta(days=3)

    def visit(self, people, when=None, crew=None):
        when = when or self.soon
        v = ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=when, ends_at=when + timedelta(hours=8), assigned_crew=crew)
        v.employees.set(people)
        return v

    def test_exact_match_sets_crew_and_clears_names(self):
        v = self.visit([self.a, self.b])
        self.assertEqual(cm.apply(), {"exact": 1, "partial": 0})
        v.refresh_from_db()
        self.assertEqual(v.assigned_crew, self.crew)
        self.assertEqual(v.employees.count(), 0)

    def test_partial_keeps_names(self):
        extra = Crew.objects.create(name="Beta", lead=self.c)
        self.crew.members.add(self.d)
        v = self.visit([self.a, self.b])
        self.assertEqual(cm.apply(), {"exact": 0, "partial": 1})
        v.refresh_from_db()
        self.assertEqual(v.assigned_crew, self.crew)
        self.assertEqual(v.employees.count(), 2)
        self.assertNotEqual(extra, v.assigned_crew)

    def test_ambiguous_left_alone_and_listed(self):
        other = Crew.objects.create(name="Beta", lead=self.a)
        other.members.set([self.b])
        v = self.visit([self.a, self.b])
        found = cm.find()
        self.assertEqual(len(found["ambiguous"]), 1)
        self.assertEqual(found["ambiguous"][0][1], ["Alpha", "Beta"])
        self.assertEqual(cm.apply(), {"exact": 0, "partial": 0})
        v.refresh_from_db()
        self.assertIsNone(v.assigned_crew)

    def test_one_person_or_no_fit_ignored(self):
        self.visit([self.a])
        self.visit([self.a, self.c])
        self.assertEqual(cm.find()["examined"], 2)
        self.assertEqual(cm.apply(), {"exact": 0, "partial": 0})

    def test_scope_upcoming_vs_all(self):
        v = self.visit([self.a, self.b], when=self.past)
        self.assertEqual(cm.apply("upcoming"), {"exact": 0, "partial": 0})
        self.assertEqual(cm.apply("all"), {"exact": 1, "partial": 0})
        v.refresh_from_db()
        self.assertEqual(v.assigned_crew, self.crew)

    def test_inactive_and_small_crews_ignored(self):
        self.crew.active = False
        self.crew.save()
        solo = Crew.objects.create(name="Solo", lead=self.c)
        self.visit([self.a, self.b])
        self.assertEqual(cm.find()["crew_count"], 0)
        self.assertEqual(solo.members.count(), 0)
        self.assertEqual(cm.apply(), {"exact": 0, "partial": 0})

    def test_visit_with_crew_untouched_and_apply_idempotent(self):
        other = Crew.objects.create(name="Beta", lead=self.c)
        v = self.visit([self.a, self.b], crew=other)
        self.assertEqual(cm.apply(), {"exact": 0, "partial": 0})
        v.refresh_from_db()
        self.assertEqual(v.assigned_crew, other)
        w = self.visit([self.a, self.b])
        self.assertEqual(cm.apply()["exact"], 1)
        self.assertEqual(cm.apply(), {"exact": 0, "partial": 0})
        w.refresh_from_db()
        self.assertEqual(w.assigned_crew, self.crew)

    def test_page_preview_and_apply(self):
        v = self.visit([self.a, self.b])
        r = self.client.get(reverse("crew_match"))
        self.assertContains(r, "Alpha")
        r = self.client.post(reverse("crew_match"), {"scope": "upcoming"}, follow=True)
        self.assertContains(r, "now show")
        v.refresh_from_db()
        self.assertEqual(v.assigned_crew, self.crew)
        self.assertContains(self.client.post(reverse("crew_match"), {"scope": "upcoming"}, follow=True), "Nothing needed changing")

    def test_page_empty_and_permissions(self):
        self.assertEqual(self.client.get(reverse("crew_match")).status_code, 200)
        u = get_user_model().objects.create_user("nope", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("crew_match")).status_code, 403)
        self.assertEqual(self.client.post(reverse("crew_match"), {}).status_code, 403)


# --------------------------------------------------------------------------
# Insurance finder and employee/sub sorter
# --------------------------------------------------------------------------
from . import insurance_scan as ins  # noqa: E402
from . import people_sort as ps  # noqa: E402
from .models import InsuranceClaim, Subcontractor  # noqa: E402


class InsuranceDetectTests(TestCase):
    def test_strong_words(self):
        for t in ("Roof replacement per claim", "adjuster coming Tuesday", "Insurance job", "customer pays deductible only"):
            self.assertTrue(ins.detect(t)[0], t)
        for t in ("Full reroof 30yr shingles", "reclaimed wood fence", "Repair flashing"):
            self.assertFalse(ins.detect(t)[0], t)

    def test_carrier_and_ambiguous_names(self):
        self.assertEqual(ins.detect("State Farm roof, hail"), (True, "State Farm", ""))
        self.assertFalse(ins.detect("Progressive overhaul of the garage roof")[0])
        self.assertEqual(ins.detect("Progressive claim for hail")[1], "Progressive")

    def test_claim_number(self):
        self.assertEqual(ins.detect("Allstate claim # ab-12345 approved")[2], "AB-12345")
        self.assertEqual(ins.detect("claim number provided later")[2], "")


class InsuranceScanTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)

    def imported(self, text, stage="scheduled", hcp="h1", number="1"):
        j = self.job(stage, hcp_id=hcp)
        Job.objects.filter(pk=j.pk).update(job_number=number)
        Note.objects.create(job=j, body=f"Imported from Housecall Pro job #{number}: {text}.")
        return j

    def test_find_skips_other_jobs_and_existing_claims(self):
        a = self.imported("State Farm claim", hcp="h1", number="1")
        self.imported("Full reroof", hcp="h2", number="2")
        c = self.imported("insurance job", hcp="h3", number="3")
        InsuranceClaim.objects.create(job=c, carrier="X")
        manual = self.job("lead")
        Note.objects.create(job=manual, body="insurance claim started")
        rows = ins.find()["rows"]
        self.assertEqual([r["job"].pk for r in rows], [a.pk])
        self.assertEqual(rows[0]["carrier"], "State Farm")

    def test_apply_makes_claims_and_closes_paid(self):
        a = self.imported("Allstate claim #99887", hcp="h1", number="1")
        b = self.imported("adjuster visit", stage="paid", hcp="h2", number="2")
        self.assertEqual(ins.apply([(a.pk, ""), (b.pk, "  Farmers  ")]), {"made": 2, "skipped": 0})
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual(a.job_type, "insurance")
        self.assertEqual((a.claim.carrier, a.claim.claim_number, a.claim.status), ("Allstate", "99887", "filed"))
        self.assertEqual((b.claim.carrier, b.claim.status), ("Farmers", "closed"))
        self.assertEqual(ins.apply([(a.pk, "x")]), {"made": 0, "skipped": 1})

    def test_unknown_carrier_default(self):
        a = self.imported("insurance job")
        ins.apply([(a.pk, "")])
        self.assertEqual(InsuranceClaim.objects.get(job=a).carrier, "Unknown insurance company")

    def test_page(self):
        a = self.imported("State Farm claim")
        self.assertContains(self.client.get(reverse("insurance_scan")), "State Farm")
        r = self.client.post(reverse("insurance_scan"), {"job": [str(a.pk)], f"carrier_{a.pk}": "State Farm"}, follow=True)
        self.assertContains(r, "marked as insurance")
        self.assertContains(self.client.get(reverse("insurance_scan")), "No imported jobs look like")
        self.assertContains(self.client.post(reverse("insurance_scan"), {}, follow=True), "nothing changed")

    def test_page_permission(self):
        u = get_user_model().objects.create_user("nope", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("insurance_scan")).status_code, 403)

    def test_importer_marks_insurance_jobs(self):
        from . import hcp_import as hcp
        self.assertEqual(hcp.job_type_for("Allstate claim roof", False), "insurance")
        self.assertEqual(hcp.job_type_for("Allstate claim roof", True), "commercial")
        self.assertEqual(hcp.job_type_for("repair flashing", False), "repair")


class PeopleSortTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.dc = Employee.objects.create(name="DC Roofing", role="laborer", phone="501-555-0100")
        self.em = Employee.objects.create(name="Emedin Perez", role="laborer", email="e@example.com")
        self.keep = Employee.objects.create(name="Miguel", role="laborer")
        self.j = self.job()
        t = timezone.now() + timedelta(days=2)
        self.v = ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=t, ends_at=t + timedelta(hours=8))
        self.v.employees.set([self.dc, self.keep])
        self.crew = Crew.objects.create(name="A", lead=self.dc)
        self.crew.members.set([self.dc, self.keep])

    def test_people_excludes_staff_and_logins(self):
        names = [p.name for p in ps.people()]
        self.assertIn("DC Roofing", names)
        self.assertNotIn("Sam Sales", names)          # sales role
        linked = Employee.objects.create(name="Has Login", role="laborer", user=self.boss)
        self.assertNotIn(linked.name, [p.name for p in ps.people()])

    def test_convert_moves_visits_crews_and_deactivates(self):
        r = ps.convert([(self.dc.pk, "DC Roofing LLC")])
        self.assertEqual((r["converted"], r["new"], r["visits"]), (1, 1, 1))
        sub = Subcontractor.objects.get(company="DC Roofing LLC")
        self.assertEqual((sub.contact_name, sub.phone), ("DC Roofing", "501-555-0100"))
        self.v.refresh_from_db(); self.dc.refresh_from_db(); self.crew.refresh_from_db()
        self.assertEqual(self.v.assigned_subcontractor, sub)
        self.assertEqual([e.pk for e in self.v.employees.all()], [self.keep.pk])
        self.assertFalse(self.dc.active)
        self.assertIsNone(self.crew.lead)
        self.assertEqual([m.pk for m in self.crew.members.all()], [self.keep.pk])

    def test_same_company_name_merges(self):
        r = ps.convert([(self.dc.pk, "DC Roofing"), (self.em.pk, "dc roofing")])
        self.assertEqual((r["converted"], r["new"], r["merged"]), (2, 1, 1))
        self.assertEqual(Subcontractor.objects.count(), 1)
        self.assertEqual(Subcontractor.objects.get().email, "e@example.com")

    def test_blank_company_uses_name_and_existing_sub_kept(self):
        existing = Subcontractor.objects.create(company="Emedin Perez")
        v2 = ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=self.v.starts_at, ends_at=self.v.ends_at, assigned_subcontractor=existing)
        v2.employees.set([self.em])
        ps.convert([(self.em.pk, "")])
        v2.refresh_from_db()
        self.assertEqual(v2.assigned_subcontractor, existing)
        self.assertEqual(v2.employees.count(), 0)
        self.assertEqual(Subcontractor.objects.count(), 1)

    def test_staff_and_unknown_skipped(self):
        r = ps.convert([(self.rep.pk, "Sam"), (99999, "Nope")])
        self.assertEqual((r["converted"], r["skipped"]), (0, 2))
        self.rep.refresh_from_db()
        self.assertTrue(self.rep.active)

    def test_page(self):
        r = self.client.get(reverse("people_sort"))
        self.assertContains(r, "DC Roofing")
        r = self.client.post(reverse("people_sort"), {f"kind_{self.dc.pk}": "sub", f"company_{self.dc.pk}": "DC Roofing",
                                                      f"kind_{self.em.pk}": "emp"}, follow=True)
        self.assertContains(r, "moved to Subcontractors")
        self.dc.refresh_from_db(); self.em.refresh_from_db()
        self.assertFalse(self.dc.active)
        self.assertTrue(self.em.active)
        self.assertContains(self.client.post(reverse("people_sort"), {}, follow=True), "nothing changed")

    def test_page_permission(self):
        u = get_user_model().objects.create_user("nope", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("people_sort")).status_code, 403)
        self.assertEqual(self.client.post(reverse("people_sort"), {}).status_code, 403)


# --------------------------------------------------------------------------
# Schedule: choose who to show
# --------------------------------------------------------------------------
class LaneFilterTests(BoardTestBase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("boss", "boss@example.com", "pw")
        self.client.force_login(self.user)

    def labels(self, board):
        return [l.label for l in board.lanes]

    def test_only_picked_people_shown(self):
        self.visit(MONDAY, assigned_crew=self.crew)
        board = sched.build_board(MONDAY, only={f"emp:{self.a.pk}"})
        self.assertIn("Al Laborer", self.labels(board))
        self.assertNotIn("Bo Laborer", self.labels(board))
        self.assertNotIn("Lee Lead", self.labels(board))
        self.assertNotIn("Roof Pros", self.labels(board))
        self.assertEqual(board.hidden > 0, True)
        self.assertEqual(board.shown, [f"emp:{self.a.pk}"])
        self.assertEqual(board.entry_count, 1)

    def test_no_or_unknown_keys_means_everyone(self):
        all_lanes = self.labels(sched.build_board(MONDAY))
        self.assertEqual(self.labels(sched.build_board(MONDAY, only=set())), all_lanes)
        self.assertEqual(self.labels(sched.build_board(MONDAY, only={"emp:99999", "attention"})), all_lanes)

    def test_needs_assignment_lane_always_kept(self):
        self.visit(MONDAY)
        board = sched.build_board(MONDAY, only={f"emp:{self.a.pk}"})
        self.assertIn("Needs assignment", self.labels(board))

    def test_crew_mode_and_sub(self):
        self.visit(MONDAY, assigned_subcontractor=self.sub)
        board = sched.build_board(MONDAY, mode=sched.CREWS, only={f"crew:{self.crew.pk}"})
        self.assertEqual(self.labels(board), ["Crew A"])
        board = sched.build_board(MONDAY, mode=sched.CREWS, only={f"sub:{self.sub.pk}"})
        self.assertEqual(self.labels(board), ["Roof Pros"])

    def test_conflicts_only_counted_for_shown_lanes(self):
        v1 = self.visit(MONDAY); v1.employees.set([self.a, self.b])
        v2 = self.visit(MONDAY); v2.employees.set([self.a])
        self.assertEqual(sched.build_board(MONDAY).conflict_pairs, 1)
        self.assertEqual(sched.build_board(MONDAY, only={f"emp:{self.b.pk}"}).conflict_pairs, 0)
        self.assertEqual(sched.build_board(MONDAY, only={f"emp:{self.a.pk}"}).conflict_pairs, 1)

    def test_choices_list_everyone_even_when_filtered(self):
        board = sched.build_board(MONDAY, only={f"emp:{self.a.pk}"})
        keys = [c[0] for c in board.choices]
        self.assertIn(f"emp:{self.b.pk}", keys)
        self.assertIn(f"sub:{self.sub.pk}", keys)

    def test_page_filters_and_keeps_choice_in_links(self):
        self.visit(MONDAY, assigned_crew=self.crew)
        url = reverse("schedule_board") + f"?start=2026-10-05&lane=emp:{self.a.pk}"
        r = self.client.get(url)
        self.assertContains(r, "Showing 1 of")
        self.assertContains(r, f"lane=emp%3A{self.a.pk}")          # prev/next keep the choice
        self.assertNotContains(r, 'data-lane="emp:%d"' % self.b.pk)
        self.assertContains(r, "Show: 1 of")
        r = self.client.get(reverse("schedule_board") + "?start=2026-10-05")
        self.assertContains(r, "Show: everyone")
        self.assertNotContains(r, "Showing ")

    def test_mode_switch_drops_the_choice(self):
        r = self.client.get(reverse("schedule_board") + f"?lane=emp:{self.a.pk}")
        crews_link = next(l for l in r.content.decode().split('"') if "mode=crews" in l and "schedule" in l)
        self.assertNotIn("lane=", crews_link)

    def test_just_me_shortcut_for_linked_employee(self):
        self.a.user = self.user
        self.a.save()
        self.assertContains(self.client.get(reverse("schedule_board")), 'data-pick="me"')

    def test_add_visit_from_board_returns_with_choice(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        url = reverse("admin:core_scheduleentry_change", args=[e.pk]) + f"?from_board=1&board_start=2026-10-05&board_days=7&board_mode=people&board_lane=emp:{self.a.pk}"
        r = self.client.post(url, {
            "job": self.job.pk, "kind": "install", "status": "planned", "assigned_crew": self.crew.pk,
            "starts_at_0": "2026-10-05", "starts_at_1": "07:00:00", "ends_at_0": "2026-10-05", "ends_at_1": "15:00:00", "notes": "",
            "work_items-TOTAL_FORMS": "0", "work_items-INITIAL_FORMS": "0", "work_items-MIN_NUM_FORMS": "0", "work_items-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context.get("errors"))
        self.assertIn(f"lane=emp%3A{self.a.pk}", r["Location"])

    def test_saved_schedule_view_drops_start(self):
        from . import saved_filters as sfmod
        q = sfmod.clean_query("start=2026-10-05&days=7&mode=people&lane=emp:1&lane=emp:2")
        self.assertNotIn("start=", q)
        self.assertIn("lane=emp%3A1", q)


# --------------------------------------------------------------------------
# Match new visits to crews automatically
# --------------------------------------------------------------------------
from . import branding as brandmod  # noqa: E402


class AutoCrewMatchTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.a, self.b, self.c = (Employee.objects.create(name=n, role="roofer") for n in ("Ann", "Bo", "Cy"))
        self.crew = Crew.objects.create(name="Alpha", lead=self.a)
        self.crew.members.set([self.b, self.c])
        self.j = self.job()
        self.t = timezone.now() + timedelta(days=3)

    def new(self, people, **kw):
        v = ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=self.t, ends_at=self.t + timedelta(hours=8), **kw)
        v.employees.set(people)
        return v

    def test_whole_crew_on_new_visit_becomes_the_crew(self):
        v = self.new([self.a, self.b, self.c])
        self.assertEqual(v.assigned_crew_id, self.crew.pk)           # the in-memory visit is kept in step
        v.refresh_from_db()
        self.assertEqual(v.assigned_crew, self.crew)
        self.assertEqual(v.employees.count(), 0)

    def test_some_of_the_crew_keeps_names(self):
        v = self.new([self.a, self.b])
        v.refresh_from_db()
        self.assertEqual(v.assigned_crew, self.crew)
        self.assertEqual(v.employees.count(), 2)

    def test_one_person_no_fit_or_existing_crew_or_sub_left_alone(self):
        outsider = Employee.objects.create(name="Di", role="roofer")
        other = Crew.objects.create(name="Beta", lead=outsider)
        sub = Subcontractor.objects.create(company="Roof Pros")
        for people, kw in (([self.a], {}), ([self.a, outsider], {}), ([self.a, self.b], {"assigned_crew": other}),
                           ([self.a, self.b], {"assigned_subcontractor": sub})):
            v = self.new(people, **kw)
            v.refresh_from_db()
            self.assertEqual(v.assigned_crew_id, kw["assigned_crew"].pk if "assigned_crew" in kw else None, people)
            self.assertEqual(v.employees.count(), len(people))

    def test_ambiguous_left_alone(self):
        other = Crew.objects.create(name="Beta", lead=self.a)
        other.members.set([self.b, self.c])
        v = self.new([self.a, self.b, self.c])
        v.refresh_from_db()
        self.assertIsNone(v.assigned_crew)

    def test_editing_an_existing_visit_is_never_touched(self):
        v = ScheduleEntry.objects.get(pk=self.new([self.a]).pk)         # opened again later, as in the edit form
        v.employees.set([self.a, self.b, self.c])                     # a later edit, not a new visit
        v.refresh_from_db()
        self.assertIsNone(v.assigned_crew)
        self.assertEqual(v.employees.count(), 3)

    def test_setting_can_turn_it_off(self):
        BrandSettings.objects.update_or_create(pk=1, defaults={"auto_crew_match": False})
        v = self.new([self.a, self.b, self.c])
        v.refresh_from_db()
        self.assertIsNone(v.assigned_crew)
        self.assertEqual(v.employees.count(), 3)

    def test_default_is_on(self):
        self.assertTrue(brandmod.current().auto_crew_match)

    def test_adding_through_the_admin_form(self):
        r = self.client.post(reverse("admin:core_scheduleentry_add"), {
            "job": self.j.pk, "kind": "install", "status": "planned", "employees": [self.a.pk, self.b.pk, self.c.pk],
            "starts_at_0": self.t.strftime("%Y-%m-%d"), "starts_at_1": "07:00:00", "ends_at_0": self.t.strftime("%Y-%m-%d"), "ends_at_1": "15:00:00", "notes": "",
            "work_items-TOTAL_FORMS": "0", "work_items-INITIAL_FORMS": "0", "work_items-MIN_NUM_FORMS": "0", "work_items-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["adminform"].form.errors)
        v = ScheduleEntry.objects.get()
        self.assertEqual(v.assigned_crew, self.crew)
        self.assertEqual(v.employees.count(), 0)

    def test_setting_is_on_the_branding_page(self):
        self.assertContains(self.client.get(reverse("admin:core_brandsettings_change", args=[1])) if BrandSettings.objects.filter(pk=1).exists()
                            else self.client.get(reverse("admin:core_brandsettings_changelist"), follow=True), "auto_crew_match")


# --------------------------------------------------------------------------
# Housecall Pro segments: one job, many days
# --------------------------------------------------------------------------
from . import job_merge as jm  # noqa: E402
from . import job_days as jdays  # noqa: E402
from .models import Estimate  # noqa: E402


class SegmentNumberTests(TestCase):
    def test_split_number(self):
        self.assertEqual(jm.split_number("1800-2"), ("1800", 2))
        self.assertEqual(jm.split_number("29000871-5"), ("29000871", 5))
        self.assertIsNone(jm.split_number("1800"))
        self.assertIsNone(jm.split_number("J00012"))
        self.assertEqual(jm.split_number("18-1~20210302"[:4]), ("18", 1))


class HcpSegmentImportTests(HcpBase):
    CUSTS = [cust("c1", "Pat", "Hayes")]

    def segs(self, *rows):
        return [hjob(n, "Pat Hayes", status=st, amount=a, **kw) for n, st, a, kw in rows]

    def test_family_becomes_one_job_with_days(self):
        plan = self.plan(self.CUSTS, self.segs(("1800-1", "Completed", "$5000.00", {}), ("1800-2", "Completed", "$0.00", {}), ("1800-3", "Completed", "$0.00", {})))
        self.assertEqual(len(plan["jobs"]), 1)
        job = plan["jobs"][0]
        self.assertEqual((job["n"], job["a"], len(job["days"])), ("1800-1", 500000, 3))
        self.assertEqual((plan["counts"]["segment_jobs"], plan["counts"]["segment_days"]), (1, 3))

    def test_not_a_family_when_customer_differs_or_alone(self):
        custs = self.CUSTS + [cust("c2", "Lee", "Moss")]
        jobs = [hjob("1800-1", "Pat Hayes"), hjob("1800-2", "Lee Moss", address="9 Elm St, Little Rock, AR 72205"), hjob("55-1", "Pat Hayes")]
        plan = self.plan(custs, jobs)
        self.assertEqual(len(plan["jobs"]), 3)
        self.assertFalse(any(j.get("days") for j in plan["jobs"]))

    def test_amounts_add_up_and_zero_dollar_family_is_skipped(self):
        plan = self.plan(self.CUSTS, self.segs(("2000-1", "Completed", "$100.00", {}), ("2000-2", "Completed", "$0.00", {}), ("2000-3", "Completed", "$100.00", {})))
        self.assertEqual((len(plan["jobs"]), plan["jobs"][0]["a"], len(plan["jobs"][0]["days"])), (1, 10000, 3))
        plan = self.plan(self.CUSTS, self.segs(("2100-1", "Completed", "$0.00", {}), ("2100-2", "Completed", "$0.00", {})))
        self.assertEqual(plan["jobs"], [])

    def test_repeated_amount_is_counted_once_and_old_double_is_fixed(self):
        plan = self.plan(self.CUSTS, self.segs(("2200-1", "Completed", "$4800.00", {}), ("2200-2", "Completed", "$4800.00", {})))
        self.assertEqual(plan["jobs"][0]["a"], 480000)
        self.run_import(self.CUSTS, self.segs(("2200-1", "Completed", "$4800.00", {})))
        job = Job.objects.get(hcp_id="2200-1")
        Job.objects.filter(pk=job.pk).update(contract_total_cents=960000)   # the old double count
        files = self.segs(("2200-1", "Completed", "$4800.00", {}), ("2200-2", "Completed", "$4800.00", {}))
        imp = self.run_import(self.CUSTS, files)
        job.refresh_from_db()
        self.assertEqual(job.contract_total_cents, 480000)
        self.assertEqual(imp.result["totals_fixed"], 1)
        Job.objects.filter(pk=job.pk).update(contract_total_cents=777700)   # edited by hand: left alone, but offered for review
        imp = self.run_import(self.CUSTS, files)
        job.refresh_from_db()
        self.assertEqual(job.contract_total_cents, 777700)
        row = imp.result["review"][0]
        self.assertEqual((row["pk"], row["now"], row["hcp"]), (job.pk, 777700, 480000))
        self.client.force_login(self.boss)
        r = self.client.post(reverse("hcp_fix_totals", args=[imp.pk]), {"job": [str(job.pk)]})
        self.assertEqual(r.status_code, 302)
        job.refresh_from_db()
        self.assertEqual(job.contract_total_cents, 480000)
        r = self.client.get(reverse("hcp_review", args=[imp.pk]))
        self.assertContains(r, "Job totals that differ")

    def test_segment_with_its_own_price_stays_a_separate_job(self):
        plan = self.plan(self.CUSTS, self.segs(("235365-1", "Completed", "$4800.00", {}), ("235365-2", "Completed", "$179.00", {}),
                                               ("235365-3", "Completed", "$179.00", {}), ("235365-4", "Completed", "$0.00", {})))
        by = {j["n"]: j for j in plan["jobs"]}
        self.assertEqual(sorted(by), ["235365-1", "235365-2", "235365-3"])
        self.assertEqual((by["235365-1"]["a"], len(by["235365-1"]["days"])), (480000, 2))     # the job plus its $0 day
        self.assertNotIn("days", by["235365-2"])
        self.assertEqual(by["235365-3"]["a"], 17900)

    def test_open_segment_makes_the_job_open(self):
        future = (timezone.now() + timedelta(days=3)).strftime("%Y-%m-%dT08:00:00-05:00")
        plan = self.plan(self.CUSTS, self.segs(("1800-1", "Completed", "$5000.00", {}), ("1800-2", "Scheduled", "$0.00", {"Job scheduled start date": future})))
        job = plan["jobs"][0]
        self.assertEqual(job["s"], "scheduled")
        self.assertTrue(any(d["o"] for d in job["days"]))

    def test_import_creates_days_and_notes_on_them(self):
        imp = self.run_import(self.CUSTS, self.segs(("1800-1", "Completed", "$5000.00", {}), ("1800-2", "Completed", "$0.00", {"Job description": "Day two, tear off"}),
                                                    ("1800-3", "Completed", "$0.00", {})))
        job = Job.objects.get(hcp_id="1800-1")
        self.assertEqual(Job.objects.count(), 1)
        self.assertEqual(job.contract_total_cents, 500000)
        days = list(job.schedule_entries.order_by("starts_at", "hcp_ref"))
        self.assertEqual(sorted(d.hcp_ref for d in days), ["1800-1", "1800-2", "1800-3"])
        self.assertTrue(all(d.status == "done" for d in days))
        note = job.notes.get(body__contains="1800-2")
        self.assertEqual(note.visit.hcp_ref, "1800-2")
        self.assertEqual(job.notes.get(body__startswith="Imported").visit.hcp_ref, "1800-1")
        self.assertEqual(imp.result["visits_created"], 3)

    def test_reimport_adds_missing_days_to_an_existing_job_once(self):
        self.run_import(self.CUSTS, self.segs(("1800-1", "Completed", "$5000.00", {})))
        job = Job.objects.get(hcp_id="1800-1")
        self.assertEqual(job.schedule_entries.count(), 0)
        files = self.segs(("1800-1", "Completed", "$5000.00", {}), ("1800-2", "Completed", "$0.00", {}), ("1800-3", "Completed", "$0.00", {}))
        imp = self.run_import(self.CUSTS, files)
        self.assertEqual(job.schedule_entries.count(), 3)
        self.assertEqual(imp.result["days_added"], 3)
        self.run_import(self.CUSTS, files)
        self.assertEqual(job.schedule_entries.count(), 3)
        self.assertEqual(Job.objects.count(), 1)

    def test_segment_that_is_still_its_own_job_waits_for_the_merge(self):
        self.run_import(self.CUSTS, self.segs(("1800-1", "Completed", "$5000.00", {})))
        other = Job.objects.get(hcp_id="1800-1")
        Job.objects.create(site=other.site, primary_contact=other.primary_contact, stage=other.stage, hcp_id="1800-2", contract_total_cents=0)
        imp = self.run_import(self.CUSTS, self.segs(("1800-1", "Completed", "$5000.00", {}), ("1800-2", "Completed", "$0.00", {}), ("1800-3", "Completed", "$0.00", {})))
        refs = sorted(other.schedule_entries.values_list("hcp_ref", flat=True))
        self.assertEqual(refs, ["1800-1", "1800-3"])
        self.assertEqual(imp.result["days_waiting_for_merge"], 1)


class JobMergeTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.contact = Contact.objects.create(name="Pat Hayes")
        self.site = Property.objects.create(contact=self.contact, address="12 Oak St", city="Little Rock")
        self.emp = Employee.objects.create(name="Cody", role="laborer")

    def seg(self, number, stage="paid", total=0, **kw):
        j = Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.s[stage], hcp_id=number, contract_total_cents=total, **kw)
        Note.objects.create(job=j, body=f"Imported from Housecall Pro job #{number}")
        return j

    def test_find_groups_by_base_customer_and_site(self):
        self.seg("1800-1"); self.seg("1800-2"); self.seg("1900-1")
        other = Contact.objects.create(name="Lee Moss")
        site2 = Property.objects.create(contact=other, address="3 Elm", city="LR")
        Job.objects.create(site=site2, primary_contact=other, stage=self.s["paid"], hcp_id="1800-3")
        groups = jm.find()
        self.assertEqual(len(groups), 1)
        self.assertEqual((groups[0]["base"], [m["number"] for m in groups[0]["members"]]), ("1800", ["1800-1", "1800-2"]))

    def test_merge_counts_a_repeated_amount_once(self):
        parent, child = self.seg("235365-1", total=480000), self.seg("235365-2", total=480000)
        g = jm.find()[0]
        self.assertTrue(g["repeated"])
        self.assertEqual(g["total_dollars"], "4,800.00")
        jm.merge(parent.pk, [child.pk])
        parent.refresh_from_db()
        self.assertEqual(parent.contract_total_cents, 480000)
        self.assertEqual(jm.counted([500, 0, 300, 0]), (800, False))
        self.assertEqual(jm.counted([480000, 480000, 17900, 17900, 17900, 17900]), (551600, True))   # repeat jobs of the same price are real

    def test_find_leaves_out_segments_with_their_own_price(self):
        self.seg("9-1", total=480000); self.seg("9-2", total=0); self.seg("9-3", total=17900); self.seg("9-4", total=17900); self.seg("9-5", total=480000)
        g = jm.find()[0]
        self.assertEqual([m["number"] for m in g["members"]], ["9-1", "9-2", "9-5"])
        self.assertEqual([x["number"] for x in g["separate"]], ["9-3", "9-4"])
        self.assertEqual(g["total_dollars"], "4,800.00")
        jm.merge(g["parent"].pk, [j.pk for j in g["children"]])
        self.assertEqual(sorted(Job.objects.values_list("hcp_id", flat=True)), ["9-1", "9-3", "9-4"])
        self.assertEqual(jm.find(), [])
        self.assertFalse(jm.stays_separate(0, 500))

    def test_suffix_order_is_numeric(self):
        for n in ("5-1", "5-2", "5-10"):
            self.seg(n)
        self.assertEqual([m["number"] for m in jm.find()[0]["members"]], ["5-1", "5-2", "5-10"])

    def test_merge_moves_everything_under_days(self):
        parent, c2, c3 = self.seg("1800-1", total=500000), self.seg("1800-2"), self.seg("1800-3")
        t = timezone.now() - timedelta(days=5)
        TimeEntry.objects.create(employee=self.emp, job=c2, clock_in=t, clock_out=t + timedelta(hours=8))
        JobFile.objects.create(job=c3, file="job_files/x.jpg", kind="photo")
        inv = Invoice.objects.create(job=c3, status="sent")
        r = jm.merge(parent.pk, [c2.pk, c3.pk])
        self.assertEqual((r["merged"], r["kept"]), (2, []))
        self.assertEqual(list(Job.objects.values_list("hcp_id", flat=True)), ["1800-1"])
        parent.refresh_from_db()
        self.assertEqual(parent.contract_total_cents, 500000)
        days = {d.hcp_ref: d for d in parent.schedule_entries.all()}
        self.assertEqual(sorted(days), ["1800-1", "1800-2", "1800-3"])
        self.assertEqual(TimeEntry.objects.get().schedule_entry, days["1800-2"])
        self.assertEqual(JobFile.objects.get().visit, days["1800-3"])
        self.assertEqual(Note.objects.get(body__contains="#1800-3").visit, days["1800-3"])
        self.assertEqual(Note.objects.get(body__contains="#1800-3").job, parent)
        inv.refresh_from_db()
        self.assertEqual(inv.job, parent)
        self.assertTrue(parent.notes.filter(body__startswith="Merged Housecall Pro segments").exists())

    def test_existing_visits_become_the_days(self):
        parent, c2 = self.seg("7-1"), self.seg("7-2")
        t = timezone.now() + timedelta(days=2)
        v = ScheduleEntry.objects.create(job=c2, kind="install", starts_at=t, ends_at=t + timedelta(hours=4))
        jm.merge(parent.pk, [c2.pk])
        v.refresh_from_db()
        self.assertEqual((v.job, v.hcp_ref), (parent, "7-2"))
        self.assertEqual(parent.schedule_entries.count(), 2)          # the real visit plus the day made for the parent

    def test_open_segment_reopens_a_finished_job(self):
        parent, c2 = self.seg("8-1", stage="paid"), self.seg("8-2", stage="scheduled")
        jm.merge(parent.pk, [c2.pk])
        parent.refresh_from_db()
        self.assertEqual(parent.stage.key, "scheduled")
        self.assertIsNone(parent.completed_at)

    def test_amounts_add(self):
        parent, c2 = self.seg("9-1", total=1000), self.seg("9-2", total=250)
        jm.merge(parent.pk, [c2.pk])
        parent.refresh_from_db()
        self.assertEqual(parent.contract_total_cents, 1250)

    def test_segment_with_something_that_cannot_move_is_kept(self):
        parent, c2 = self.seg("6-1"), self.seg("6-2")
        Estimate.objects.create(job=parent, version=1, tier="single")
        Estimate.objects.create(job=c2, version=1, tier="single")
        r = jm.merge(parent.pk, [c2.pk])
        self.assertEqual((r["merged"], r["kept"]), (0, ["6-2"]))
        self.assertTrue(Job.objects.filter(hcp_id="6-2").exists())
        self.assertEqual(Estimate.objects.filter(job=c2).count(), 1)

    def test_merge_all_and_idempotent(self):
        for n in ("1-1", "1-2", "2-1", "2-2", "2-3"):
            self.seg(n)
        r = jm.merge_all()
        self.assertEqual((r["families"], r["merged"]), (2, 3))
        self.assertEqual(jm.merge_all()["families"], 0)

    def test_page(self):
        self.seg("1800-1"); self.seg("1800-2")
        r = self.client.get(reverse("merge_jobs"))
        self.assertContains(r, "1800-2")
        p = jm.find()[0]["parent"].pk
        r = self.client.post(reverse("merge_jobs"), {"family": [str(p)]}, follow=True)
        self.assertContains(r, "now hold 2 days")
        self.assertEqual(Job.objects.count(), 1)
        self.assertContains(self.client.post(reverse("merge_jobs"), {}, follow=True), "nothing changed")
        self.assertContains(self.client.get(reverse("merge_jobs")), "No families")

    def test_page_owner_only(self):
        u = get_user_model().objects.create_user("nope", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("merge_jobs")).status_code, 403)
        self.assertEqual(self.client.post(reverse("merge_jobs"), {}).status_code, 403)


class JobDaysTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.j = self.job()
        self.emp = Employee.objects.create(name="Cody", role="laborer")

    def visit(self, days_ago, **kw):
        t = timezone.now() - timedelta(days=days_ago)
        return ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=t, ends_at=t + timedelta(hours=8), **kw)

    def test_needs_two_visits(self):
        self.visit(1)
        self.assertIsNone(jdays.build(self.j))

    def test_days_with_notes_hours_photos(self):
        a, b = self.visit(3, hcp_ref="1-1"), self.visit(2, hcp_ref="1-2")
        Note.objects.create(job=self.j, body="Tear off done", visit=a)
        Note.objects.create(job=self.j, body="General note")
        t = a.starts_at
        TimeEntry.objects.create(employee=self.emp, job=self.j, schedule_entry=b, clock_in=t, clock_out=t + timedelta(hours=6))
        JobFile.objects.create(job=self.j, file="job_files/a.jpg", kind="photo", visit=a)
        info = jdays.build(self.j)
        self.assertEqual([d["n"] for d in info["days"]], [1, 2])
        self.assertEqual([n.body for n in info["days"][0]["notes"]], ["Tear off done"])
        self.assertEqual((info["days"][0]["photo_count"], float(info["days"][1]["hours"])), (1, 6.0))
        self.assertEqual([n.body for n in info["loose"]["notes"]], ["General note"])

    def test_job_page_shows_days(self):
        self.visit(3, hcp_ref="1-1"); self.visit(2, hcp_ref="1-2")
        r = self.client.get(reverse("admin:core_job_change", args=[self.j.pk]) + "?edit=1")
        self.assertContains(r, "Day 1")
        self.assertContains(r, "1-2")

    def test_job_page_without_days_has_no_days_section(self):
        self.visit(1)
        r = self.client.get(reverse("admin:core_job_change", args=[self.j.pk]) + "?edit=1")
        self.assertNotContains(r, "Day 1")

    def test_new_note_goes_on_todays_visit_when_exactly_one(self):
        self.visit(0)
        n = Note.objects.create(job=self.j, body="Rain at 2pm")
        self.assertIsNotNone(n.visit_id)
        self.visit(0)
        n2 = Note.objects.create(job=self.j, body="Two visits today now")
        self.assertIsNone(n2.visit_id)

    def test_new_note_with_no_visit_today_is_general(self):
        self.visit(5)
        self.assertIsNone(Note.objects.create(job=self.j, body="Later").visit_id)


class JobNumberTests(HcpBase):
    CUSTS = [cust("c1", "Pat", "Hayes")]

    def test_new_import_uses_the_hcp_number_and_keeps_old_j_number_searchable(self):
        self.run_import(self.CUSTS, [hjob("235365", "Pat Hayes")])
        job = Job.objects.get()
        self.assertEqual(job.job_number, "235365")
        from core import search
        self.assertTrue(search.search(f"J{job.pk:05d}")["jobs"])

    def test_repeated_hcp_number_keeps_a_j_number_for_the_later_job(self):
        from core import job_numbers as jn
        taken = set()
        self.assertEqual(jn.pick("1800-1", taken), "1800-1")
        self.assertEqual(jn.pick("1800-1~2025-01-02", taken), "")
        self.assertEqual(jn.pick("x" * 30, taken), "")
        self.assertEqual(jn.pick("", taken), "")

    def test_page_switches_existing_jobs_once(self):
        contact = Contact.objects.create(name="Pat Hayes")
        site = Property.objects.create(contact=contact, address="12 Oak St", city="LR")
        stage = StageDefinition.objects.first()
        a = Job.objects.create(site=site, primary_contact=contact, stage=stage, hcp_id="500")
        b = Job.objects.create(site=site, primary_contact=contact, stage=stage, hcp_id="500~2025-02-03")
        c = Job.objects.create(site=site, primary_contact=contact, stage=stage)
        self.assertTrue(a.job_number.startswith("J"))
        self.assertContains(self.client.get(reverse("job_numbers")), "1</b> job")
        r = self.client.post(reverse("job_numbers"))
        self.assertEqual(r.status_code, 302)
        for j in (a, b, c):
            j.refresh_from_db()
        self.assertEqual((a.job_number, b.job_number[0], c.job_number[0]), ("500", "J", "J"))
        self.assertContains(self.client.get(reverse("job_numbers")), "already shows")


class NextJobNumberTests(HcpBase):
    def setUp(self):
        super().setUp()
        self.contact = Contact.objects.create(name="Pat Hayes")
        self.site = Property.objects.create(contact=self.contact, address="12 Oak St", city="LR")
        self.stage = StageDefinition.objects.first()

    def make(self):
        return Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.stage)

    def test_without_a_counter_new_jobs_get_j_numbers(self):
        self.assertTrue(self.make().job_number.startswith("J"))

    def test_counter_counts_up_and_skips_taken_numbers(self):
        from core import job_numbers as jn
        Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.stage, hcp_id="29000002", job_number="29000002")
        jn.set_next(29000001)
        self.assertEqual([self.make().job_number for _ in range(3)], ["29000001", "29000003", "29000004"])
        self.assertEqual(BrandSettings.objects.get(pk=1).next_job_number, 29000005)
        jn.set_next("")
        self.assertTrue(self.make().job_number.startswith("J"))

    def test_page_saves_the_counter_and_suggests_the_next_number(self):
        Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.stage, job_number="29000117")
        r = self.client.get(reverse("job_numbers"))
        self.assertContains(r, "29000118")
        self.client.post(reverse("job_numbers"), {"next_number": "29,000,118"})
        self.assertEqual(self.make().job_number, "29000118")
        r = self.client.post(reverse("job_numbers"), {"next_number": "abc"}, follow=True)
        self.assertContains(r, "digits only")
        self.assertEqual(BrandSettings.objects.get(pk=1).next_job_number, 29000119)


class ChangeJobNumberTests(HcpBase):
    def setUp(self):
        super().setUp()
        self.contact = Contact.objects.create(name="Pat Hayes")
        self.site = Property.objects.create(contact=self.contact, address="12 Oak St", city="LR")
        self.stage = StageDefinition.objects.first()
        self.job = Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.stage, job_number="29000117")
        self.other = Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.stage, job_number="29000118")
        self.url = reverse("admin:core_job_change", args=[self.job.pk]) + "?edit=1"

    def test_owner_sees_the_box_and_other_roles_do_not(self):
        self.assertContains(self.client.get(self.url), "new_job_number")
        clerk = get_user_model().objects.create_user("pm1", "p@example.com", "pw", is_staff=True)
        clerk.user_permissions.add(*Permission.objects.filter(codename__in=["view_job", "change_job"], content_type__app_label="core"))
        self.client.force_login(clerk)
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "new_job_number")

    def test_form_refuses_a_number_another_job_has_and_accepts_a_free_one(self):
        from core.admin import JobAdminForm
        bad = JobAdminForm({"new_job_number": "29000118"}, instance=self.job)
        bad.is_valid()
        self.assertIn("new_job_number", bad.errors)
        self.assertIn("already the number", bad.errors["new_job_number"][0])
        ok = JobAdminForm({"new_job_number": " 29000200 "}, instance=self.job)
        ok.is_valid()
        self.assertEqual(ok.cleaned_data["new_job_number"], "29000200")
        same = JobAdminForm({"new_job_number": "29000117"}, instance=self.job)
        same.is_valid()
        self.assertEqual(same.cleaned_data["new_job_number"], "")

    def test_saving_renumbers_the_job_notes_it_and_old_number_still_searches(self):
        from django.contrib import admin as dj_admin
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory
        from core.admin import JobAdminForm
        from core import search
        request = RequestFactory().post("/")
        request.user = self.boss
        request.session = {}
        request._messages = FallbackStorage(request)
        form = JobAdminForm({"new_job_number": "29000200"}, instance=self.job)
        self.assertTrue(form.is_valid() or "new_job_number" not in form.errors)
        dj_admin.site._registry[Job].save_model(request, self.job, form, True)
        self.job.refresh_from_db()
        self.assertEqual(self.job.job_number, "29000200")
        self.assertTrue(self.job.notes.filter(body__contains="changed from 29000117 to 29000200").exists())
        self.assertTrue(search.search("29000200")["jobs"])
        old = search.search("29000117")                                  # the number it used to have still finds it
        self.assertEqual([j["id"] for j in old["jobs"]], [self.job.pk])
        self.assertTrue(old["customers"])


class SplitDayTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.contact = Contact.objects.create(name="Pat Hayes")
        self.site = Property.objects.create(contact=self.contact, address="12 Oak St", city="LR")
        self.emp = Employee.objects.create(name="Cody", role="laborer")
        self.job = Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.s["paid"], hcp_id="235365-1", contract_total_cents=480000)
        t = timezone.now() - timedelta(days=40)
        self.d1 = ScheduleEntry.objects.create(job=self.job, kind="install", starts_at=t, ends_at=t + timedelta(hours=8), status="done", hcp_ref="235365-1")
        self.d2 = ScheduleEntry.objects.create(job=self.job, kind="install", starts_at=t + timedelta(days=30), ends_at=t + timedelta(days=30, hours=2), status="done", hcp_ref="235365-2")
        self.note = Note.objects.create(job=self.job, body="Gutter cleaning", visit=self.d2)
        self.file = JobFile.objects.create(job=self.job, file="job_files/x.jpg", kind="photo", visit=self.d2)
        self.hours = TimeEntry.objects.create(employee=self.emp, job=self.job, schedule_entry=self.d2, clock_in=t, clock_out=t + timedelta(hours=2))

    def test_split_moves_the_day_with_its_notes_photos_and_hours(self):
        from core import job_split
        new = job_split.split(self.job.pk, self.d2.pk, 17900, self.boss)
        self.assertEqual((new.hcp_id, new.job_number, new.contract_total_cents), ("235365-2", "235365-2", 17900))
        for obj in (self.d2, self.note, self.file, self.hours):
            obj.refresh_from_db()
            self.assertEqual(obj.job, new)
        self.assertEqual(self.job.schedule_entries.count(), 1)
        self.job.refresh_from_db()
        self.assertEqual(self.job.contract_total_cents, 480000)                  # money on the original job is not touched
        self.assertTrue(self.job.notes.filter(body__contains="split out into its own job").exists())
        self.assertTrue(new.notes.filter(body__contains="Split out of job").exists())

    def test_the_jobs_own_first_day_and_a_dayless_job_cannot_be_split(self):
        from core import job_split
        with self.assertRaises(job_split.CannotSplit):
            job_split.split(self.job.pk, self.d1.pk)
        other = ScheduleEntry.objects.create(job=self.job, kind="install", starts_at=self.d2.starts_at, ends_at=self.d2.ends_at)   # no Housecall Pro number
        with self.assertRaises(job_split.CannotSplit):
            job_split.split(self.job.pk, other.pk)

    def test_button_and_view_are_for_owner_and_admin_only(self):
        r = self.client.get(reverse("admin:core_job_change", args=[self.job.pk]) + "?edit=1")
        self.assertContains(r, "Split into its own job")
        self.assertEqual(r.content.decode().count(">Split into its own job<"), 1)      # only the later day has the button
        r = self.client.post(reverse("split_day", args=[self.job.pk]), {"visit": self.d2.pk, "price": "$179"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Job.objects.get(hcp_id="235365-2").contract_total_cents, 17900)
        clerk = get_user_model().objects.create_user("pm2", "p2@example.com", "pw", is_staff=True)
        self.client.force_login(clerk)
        self.assertEqual(self.client.post(reverse("split_day", args=[self.job.pk]), {"visit": self.d2.pk}).status_code, 403)

    def test_bad_price_is_refused_without_changing_anything(self):
        r = self.client.post(reverse("split_day", args=[self.job.pk]), {"visit": self.d2.pk, "price": "abc"}, follow=True)
        self.assertContains(r, "dollar amount")
        self.assertEqual(Job.objects.count(), 1)


from django.core.management.base import CommandError  # noqa: E402


class DemoPackageTests(TestCase):
    """The fictional Housecall Pro files used to demo the importer, and the guarded reset for the demo copy."""

    def setUp(self):
        call_command("seed_stages", verbosity=0)

    def loaded(self):
        from core import demo_hcp
        custs, jobs = demo_hcp.build()
        imp = hcp.build_import(None, stream(demo_hcp.to_csv(demo_hcp.CUST_COLS, custs)), stream(demo_hcp.to_csv(demo_hcp.JOB_COLS, jobs)))
        with override_settings(HCP_IMPORT_SYNC=True):
            self.assertEqual(hcp.start(imp.pk), "")
        imp.refresh_from_db()
        return imp

    def test_files_are_fictional_and_stable(self):
        from core import demo_hcp
        a, b = demo_hcp.build(), demo_hcp.build()
        self.assertEqual(a, b)
        text = demo_hcp.to_csv(demo_hcp.JOB_COLS, a[1]) + demo_hcp.to_csv(demo_hcp.CUST_COLS, a[0])
        self.assertNotIn("@gmail", text)
        for row in a[0]:
            self.assertTrue(row["Email"] == "" or row["Email"].endswith("example.com") or "@" not in row["Email"] or row["Email"].split("@")[-1].startswith("example"), row["Email"])

    def test_quirks_come_through_the_importer(self):
        imp = self.loaded()
        self.assertEqual(imp.status, "done", imp.message)
        # multi-day job: one job, $11,850 once, extra days at $0
        job = Job.objects.get(hcp_id="29000410-1")
        self.assertEqual(job.contract_total_cents, 1185000)
        self.assertFalse(Job.objects.filter(hcp_id__in=["29000410-2", "29000410-3"]).exists())
        # entry slip counted once
        self.assertEqual(Job.objects.get(hcp_id="29000430-1").contract_total_cents, 480000)
        # repeat service: main job plus four separate $179 jobs
        self.assertEqual(Job.objects.get(hcp_id="29000450-1").contract_total_cents, 480000)
        self.assertEqual(Job.objects.filter(hcp_id__startswith="29000450-", contract_total_cents=17900).count(), 4)
        # long commercial job: twelve days, one price
        big = Job.objects.get(hcp_id="29000500-1")
        self.assertEqual(big.contract_total_cents, 14200000)
        self.assertEqual(big.schedule_entries.count(), 12)
        self.assertEqual(Job.objects.get(hcp_id="29000103").job_number, "29000103")

    def test_running_twice_changes_nothing(self):
        self.loaded()
        n = (Job.objects.count(), Contact.objects.count())
        self.loaded()
        self.assertEqual((Job.objects.count(), Contact.objects.count()), n)

    def test_reset_refuses_when_not_a_demo(self):
        self.loaded()
        n = Job.objects.count()
        with override_settings(DEMO_MODE=False), self.assertRaises(CommandError):
            call_command("demo_reset", verbosity=0)
        self.assertEqual(Job.objects.count(), n)

    def test_demo_reload_adds_invoices_and_payments(self):
        from core.models import Invoice, Payment
        with override_settings(DEMO_MODE=True):
            call_command("demo_reset", "--load", verbosity=0)
        self.assertGreater(Invoice.objects.count(), 20)
        job = Job.objects.get(hcp_id="29000410-1")
        self.assertEqual(job.invoices.count(), 1)
        self.assertEqual(job.cost_summary()["collected_cents"], 1185000)
        self.assertTrue(Payment.objects.exists())
        self.assertFalse(Job.objects.filter(stage__key="paid", invoices__isnull=True, contract_total_cents__gt=0).exists())
        n = Invoice.objects.count()
        from core import demo_seed
        self.assertEqual(demo_seed.add_invoices(), 0)           # asking again adds nothing
        self.assertEqual(Invoice.objects.count(), n)

    def test_reset_in_demo_mode_reloads(self):
        self.loaded()
        with override_settings(DEMO_MODE=True):
            call_command("demo_reset", "--load", verbosity=0)
            n = Job.objects.count()                      # the reload adds a few jobs that only have estimates
            self.assertGreater(n, 64)
            call_command("demo_reset", "--load", verbosity=0)
        self.assertEqual(Job.objects.count(), n)

    def test_badge_only_in_demo_mode(self):
        from core import branding
        self.assertIsNone(branding.environment_badge())
        with override_settings(DEMO_MODE=True):
            self.assertEqual(branding.environment_badge()[1], "warning")

    def test_admin_shows_badge_in_demo_mode(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_superuser("demoboss", "d@example.com", "pw-for-test-1")
        self.client.force_login(u)
        with override_settings(DEMO_MODE=True):
            html = self.client.get("/admin/").content.decode()
        self.assertIn("DEMO - fictional data", html)
        self.assertNotIn("DEMO - fictional data", self.client.get("/admin/").content.decode())


class LandingPageTests(TestCase):
    def test_root_shows_sign_in_without_login(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Sign in")
        self.assertContains(r, "/admin/")
        self.assertNotContains(r, "fictional")

    def test_demo_copy_says_so(self):
        with override_settings(DEMO_MODE=True):
            self.assertContains(self.client.get("/"), "fictional")


class JobOverviewTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.j = self.job("scheduled", name="Pat Hayes", contract_total_cents=1000000, heads_up="Call before arriving")
        self.j.primary_contact.phone = "501-555-0100"
        self.j.primary_contact.save()
        self.invoice(self.j, 600000, paid=250000)
        Note.objects.create(job=self.j, body="Gate code is 1234", pinned=True)
        now = timezone.now()
        ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=now + timedelta(days=2), ends_at=now + timedelta(days=2, hours=8))
        ScheduleEntry.objects.create(job=self.j, kind="inspection", starts_at=now - timedelta(days=9), ends_at=now - timedelta(days=9) + timedelta(hours=1), status="done")
        self.change = reverse("admin:core_job_change", args=[self.j.pk])

    def test_opening_a_job_shows_the_overview_not_the_form(self):
        r = self.client.get(self.change)
        self.assertRedirects(r, reverse("job_overview", args=[self.j.pk]), fetch_redirect_response=False)
        html = self.client.get(self.change, follow=True).content.decode()
        for want in ("Pat Hayes", "Call before arriving", "$10,000.00", "$2,500.00", "$7,500.00", "Gate code is 1234", "tel:5015550100", "Edit", "Earlier days (1)"):
            self.assertIn(want, html)
        self.assertNotIn('name="_save"', html)
        self.assertIn("Job numbers", html)           # the sidebar is there (it comes from the admin context)

    def test_shortcut_bar_links_to_the_form_tabs(self):
        html = self.client.get(reverse("job_overview", args=[self.j.pk])).content.decode()
        for tab in ("schedule_entries", "estimates", "invoices", "material_orders", "time_entries", "sub_work_orders", "notes"):
            self.assertIn(f"?edit=1#{tab}", html)
        # the tab names are the form's own inline prefixes, so Unfold opens the right tab
        form = self.client.get(self.change + "?edit=1")
        prefixes = {fs.formset.prefix for fs in form.context["inline_admin_formsets"]}
        self.assertTrue({"schedule_entries", "estimates", "invoices", "material_orders", "time_entries", "sub_work_orders", "notes"} <= prefixes)

    def test_edit_button_opens_the_form(self):
        r = self.client.get(self.change + "?edit=1")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'name="_save"')

    def test_saving_returns_to_the_overview(self):
        r = self.client.get(self.change + "?edit=1")
        # post only what the form needs, the way the edit page does
        form = r.context["adminform"].form
        post = {}
        for name, field in form.fields.items():
            val = form.initial.get(name)
            if val is not None and not hasattr(val, "pk") and not isinstance(val, (list, dict)):
                post[name] = val
        post.update({"site": self.j.site_id, "primary_contact": self.j.primary_contact_id, "stage": self.j.stage_id, "job_type": self.j.job_type,
                     "heads_up": "Call first", "contract_total_cents": 1000000})
        for prefix in [fs.formset.prefix for fs in r.context["inline_admin_formsets"]]:
            post.update({f"{prefix}-TOTAL_FORMS": 0, f"{prefix}-INITIAL_FORMS": 0, f"{prefix}-MIN_NUM_FORMS": 0, f"{prefix}-MAX_NUM_FORMS": 1000})
        r = self.client.post(self.change + "?edit=1", {**post, "_save": "Save"})
        self.assertRedirects(r, reverse("job_overview", args=[self.j.pk]), fetch_redirect_response=False)
        self.j.refresh_from_db()
        self.assertEqual(self.j.heads_up, "Call first")

    def test_money_hidden_without_invoice_permission(self):
        self.limited_user("view_job", "view_property", "view_contact", "view_scheduleentry", "view_note")
        html = self.client.get(reverse("job_overview", args=[self.j.pk])).content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertNotIn("contract total", html)
        self.assertNotIn(">Edit<", html)

    def test_needs_permission_and_unknown_job(self):
        self.limited_user("view_contact")
        self.assertEqual(self.client.get(reverse("job_overview", args=[self.j.pk])).status_code, 403)
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse("job_overview", args=[999999])).status_code, 404)

    def test_data_layer(self):
        from core import job_overview
        d = job_overview.build(self.j)
        self.assertEqual((d["money"]["contract"], d["money"]["collected"], d["money"]["to_collect"], d["money"]["invoiced"]), (1000000, 250000, 750000, 600000))
        self.assertEqual((len(d["upcoming"]), len(d["earlier"]), d["counts"]["visits"], d["counts"]["notes"]), (1, 1, 2, 1))


class DashboardCardLinkTests(DashboardBase):
    def setUp(self):
        super().setUp()
        today = timezone.localdate()
        self.recent = self.job("contracted", name="Recent Buyer", address="1 New St", contract_total_cents=500000, sold_at=today, completed_at=today)
        self.old = self.job("paid", name="Old Buyer", address="2 Old St", contract_total_cents=300000, sold_at=today - timedelta(days=200), completed_at=today - timedelta(days=190))
        Job.objects.filter(pk=self.old.pk).update(created_at=timezone.now() - timedelta(days=200))
        Contact.objects.filter(pk=self.old.primary_contact_id).update(created_at=timezone.now() - timedelta(days=200))
        self.inv = self.invoice(self.recent, 500000, paid=200000)
        self.inv.payments.update(received_at=today)
        self.page = self.client.get(reverse("dashboard")).context

    def url_of(self, key):
        return next(s.url for s in self.page["d"].stats if s.key == key)

    def names_on(self, url):
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, url)
        return r.content.decode()

    def test_every_stat_card_has_a_link_that_opens_and_filters(self):
        for key in ("sold", "jobs_sold", "completed", "new_jobs"):
            html = self.names_on(self.url_of(key))
            self.assertIn("1 New St", html, key)
            self.assertNotIn("2 Old St", html, key)
        html = self.names_on(self.url_of("new_customers"))
        self.assertIn("Recent Buyer", html)
        self.assertNotIn("Old Buyer", html)
        old_inv = self.invoice(self.old, 300000, paid=300000)
        old_inv.payments.update(received_at=timezone.localdate() - timedelta(days=150))
        html = self.names_on(self.url_of("collected"))
        self.assertIn(reverse("admin:core_invoice_change", args=[self.inv.pk]), html)
        self.assertNotIn(reverse("admin:core_invoice_change", args=[old_inv.pk]), html)

    def test_money_cards_link_to_the_unpaid_and_draft_pages(self):
        urls = self.page["d"].owed_urls
        self.assertEqual(self.client.get(urls["owed"]).status_code, 200)
        self.assertEqual(self.client.get(urls["overdue"]).status_code, 200)
        self.assertEqual(self.client.get(urls["drafts"]).status_code, 200)
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertEqual(html.count('class="db-stretch"'), 9)         # six results cards and three money cards

    def test_no_links_to_pages_the_viewer_cannot_open(self):
        self.limited_user("view_scheduleentry", "view_property")
        ctx = self.client.get(reverse("dashboard")).context
        self.assertTrue(all(not s.url for s in ctx["d"].stats))
        self.assertTrue(all(not r["url"] for r in ctx["d"].stages))
        self.assertNotContains(self.client.get(reverse("dashboard")), 'class="db-stretch"')

    def test_pipeline_stage_rows_open_the_jobs_list_for_that_stage(self):
        rows = self.page["d"].stages
        self.assertTrue(rows)
        row = next(r for r in rows if r["count"])
        self.assertIn(f"stage__id__exact={row['id']}", row["url"])
        html = self.names_on(row["url"])
        self.assertIn("Recent Buyer", html)
        self.assertContains(self.client.get(reverse("dashboard")), f'href="{row["url"]}"'.replace("&", "&amp;"))


class DashboardRightNowLinkTests(DashboardScheduleTests):
    def test_right_now_facts_and_names_link_through(self):
        v = self.visit(0, assigned_crew=self.crew)
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, 'id="db-today-count"')
        self.assertContains(r, 'id="db-week-count"')
        self.assertContains(r, f'href="{reverse("admin:core_job_change", args=[self.j.pk])}">Hayes</a>')
        self.assertEqual(self.client.get(r.context["links"]["week"]).status_code, 200)

    def test_estimates_waiting_links_to_the_sent_list(self):
        from core.models import Estimate
        self.visit(0, assigned_crew=self.crew)
        Estimate.objects.create(job=self.j, status="sent")
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, 'id="db-estimates-waiting"')
        self.assertEqual(self.client.get(r.context["links"]["estimates"]).status_code, 200)

    def test_limited_login_gets_no_job_or_estimate_links(self):
        self.visit(0, assigned_crew=self.crew)
        self.limited_user("view_scheduleentry", "view_property")
        r = self.client.get(reverse("dashboard"))
        self.assertNotContains(r, f'href="{reverse("admin:core_job_change", args=[self.j.pk])}">Hayes</a>')
        self.assertEqual(r.context["links"]["estimates"], "")

    def test_clocked_in_rows_link_to_the_job(self):
        emp = Employee.objects.create(name="Al Crew")
        TimeEntry.objects.create(employee=emp, job=self.j, clock_in=timezone.now())
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, f'href="{reverse("admin:core_job_change", args=[self.j.pk])}">')
        self.assertContains(r, "open time entries")


class MailErrorDetailTests(TestCase):
    def test_server_reply_is_shown(self):
        import smtplib
        from core.estimates import mail_error_detail
        self.assertEqual(mail_error_detail(smtplib.SMTPDataError(450, b"The domain is not verified")), "SMTPDataError: 450 The domain is not verified")
        self.assertIn("a@b.com: 550", mail_error_detail(smtplib.SMTPRecipientsRefused({"a@b.com": (550, b"No such user")})))
        self.assertEqual(mail_error_detail(ValueError("secret")), "ValueError")                  # unknown errors never echo their text


class OfflineShellTests(MyDayBase):
    def test_service_worker_is_public_and_served_from_the_root(self):
        r = self.client.get("/sw.js")
        self.assertEqual(r.status_code, 200)
        self.assertIn("javascript", r["Content-Type"])
        self.assertEqual(r["Cache-Control"], "no-cache")
        body = r.content.decode()
        self.assertIn("logout", body)                            # signing out wipes the saved pages
        self.assertIn("myday", body)

    def test_service_worker_is_reachable_while_a_password_change_is_pending(self):
        from .middleware import require
        require(self.al_user)
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get("/sw.js").status_code, 200)

    def test_crew_pages_register_it_and_other_pages_do_not(self):
        self.client.force_login(self.al_user)
        self.visit()
        marker = "navigator.serviceWorker.register"
        self.assertContains(self.client.get(reverse("field_mode")), marker)
        self.assertContains(self.client.get(reverse("myday")), marker)
        self.assertContains(self.client.get(reverse("job_photos", args=[self.job1.pk])), marker)
        self.client.force_login(get_user_model().objects.create_superuser("boss_sw", password="pw"))
        self.assertNotContains(self.client.get(reverse("dashboard")), marker)

    def test_view_as_does_not_cache_someone_elses_page(self):
        self.assertIn("'hello'", self.client.get("/sw.js").content.decode())      # the person is checked on every visit


class FieldModeTests(MyDayBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.al_user)

    def test_giant_buttons_for_todays_visit(self):
        v = self.visit()
        r = self.client.get(reverse("field_mode"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f"{reverse('job_photos', args=[self.job1.pk])}?camera=1&amp;visit={v.pk}")
        self.assertContains(r, "Directions")
        self.assertContains(r, reverse("myday"))                      # sidebar and the clock button

    def test_call_the_office_uses_the_branding_phone(self):
        from core.models import BrandSettings
        BrandSettings.objects.update_or_create(pk=1, defaults={"company_phone": "501-555-0199"})
        self.assertContains(self.client.get(reverse("field_mode")), "tel:5015550199")

    def test_no_office_button_without_a_phone(self):
        self.assertNotContains(self.client.get(reverse("field_mode")), "Call the office")

    def test_empty_day_message(self):
        self.assertContains(self.client.get(reverse("field_mode")), "Nothing scheduled for you today")

    def test_login_without_employee_gets_a_friendly_message(self):
        u = get_user_model().objects.create_user("nolink2", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertContains(self.client.get(reverse("field_mode")), "isn&rsquo;t linked")

    def test_manager_without_employee_can_view_as_a_crew_member(self):
        self.visit()
        boss = get_user_model().objects.create_superuser("boss60", password="pw")
        self.client.force_login(boss)
        r = self.client.get(reverse("field_mode"))
        self.assertContains(r, "Pick a person above")
        self.assertContains(r, reverse("field_mode"))                  # sidebar entry
        r = self.client.get(reverse("field_mode"), {"as": self.al.pk})
        self.assertContains(r, "Viewing Al Laborer")
        self.assertContains(r, "Take photos")
        self.assertContains(r, f"{reverse('myday')}?as={self.al.pk}")

    def test_crew_cannot_view_as_someone_else(self):
        self.visit()
        r = self.client.get(reverse("field_mode"), {"as": self.lead.pk})
        self.assertNotContains(r, "Viewing")
        self.assertNotContains(r, "View as:")

    def test_sidebar_entry_for_crew(self):
        self.assertContains(self.client.get(reverse("myday")), reverse("field_mode"))

    def test_phone_styles_on_my_day_and_photos(self):
        self.assertContains(self.client.get(reverse("myday")), "max-width: 700px")
        self.client.force_login(get_user_model().objects.create_superuser("boss59", password="pw"))
        self.assertContains(self.client.get(reverse("job_photos", args=[self.job1.pk])), "#ph-cam")



class WeatherTests(MyDayBase):
    """Forecast flags: Open-Meteo is replaced by a fake; WEATHER_ENABLED is off in the test runner so nothing else touches the network."""
    def setUp(self):
        super().setUp()
        from . import weather
        weather._cache.clear()
        self.weather = weather
        self.today = timezone.localdate()
        site = self.job1.site
        site.latitude, site.longitude = 35.1, -92.4
        site.save()
        self.rain = {1: 70}          # day offset -> chance of rain
        self.wind = {}
        self.fail = False
        self.on = override_settings(WEATHER_ENABLED=True)
        self.on.enable()
        self.addCleanup(self.on.disable)
        self.addCleanup(weather._cache.clear)

        def fake(url):
            if self.fail:
                from urllib.error import URLError
                raise URLError("down")
            days = [self.today + timedelta(days=i) for i in range(8)]
            return {"daily": {
                "time": [d.isoformat() for d in days],
                "precipitation_probability_max": [self.rain.get(i, 10) for i in range(8)],
                "precipitation_sum": [0.4 if self.rain.get(i, 10) >= 40 else 0 for i in range(8)],
                "wind_speed_10m_max": [self.wind.get(i, 8) for i in range(8)],
            }}
        self.patch = mock.patch.object(weather, "_fetch_json", fake)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.boss = get_user_model().objects.create_superuser("wxboss", password="pw")

    def test_flags_rain_and_wind_days_only(self):
        self.wind = {2: 30}
        f = self.weather.forecast()
        self.assertEqual(f[self.today + timedelta(days=1)]["text"], "70% rain")
        self.assertEqual(f[self.today + timedelta(days=2)]["text"], "wind 30 mph")
        self.assertFalse(f[self.today]["risky"])

    def test_unreachable_service_means_no_forecast_and_no_error(self):
        self.fail = True
        self.assertEqual(self.weather.forecast(), {})
        self.fail = False                                      # service back, but a failure is remembered for a few minutes
        self.assertEqual(self.weather.forecast(), {})
        self.weather._cache.clear()
        self.assertTrue(self.weather.forecast())
        self.weather._cache.clear()
        self.fail = True
        self.weather.forecast()
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_setting_can_switch_it_off(self):
        with override_settings(WEATHER_ENABLED=False):
            self.assertEqual(self.weather.forecast(), {})

    def test_location_is_the_middle_of_geocoded_properties_or_the_setting(self):
        self.assertEqual(self.weather.location(), (35.1, -92.4))
        with override_settings(WEATHER_LAT="30.5", WEATHER_LON="-90.1"):
            self.assertEqual(self.weather.location(), (30.5, -90.1))
        Property.objects.update(latitude=None, longitude=None)
        self.assertIsNone(self.weather.location())
        self.assertEqual(self.weather.forecast(), {})

    def test_watch_lists_roof_visits_on_risky_days_only(self):
        roof = self.visit(days=1, kind="install")
        self.visit(days=1, kind="delivery")                    # not weather-sensitive
        self.visit(days=3, kind="install")                     # fine day
        rows = self.weather.watch(self.today)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["count"], 1)
        self.assertEqual(rows[0]["visits"][0]["id"], roof.pk)
        self.assertEqual(rows[0]["text"], "70% rain")

    def test_dashboard_card(self):
        self.visit(days=1, kind="install")
        self.client.force_login(self.boss)
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, 'id="db-weather"')
        self.assertContains(r, "70% rain")
        self.rain = {}
        self.weather._cache.clear()
        self.assertNotContains(self.client.get(reverse("dashboard")), 'id="db-weather"')

    def test_visit_list_badge(self):
        self.visit(days=1, kind="tearoff")
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("visit_list")), "70% rain")

    def test_board_day_header_chip(self):
        self.client.force_login(self.boss)
        # the rainy day is tomorrow; start the board there so a week that snaps to Monday never hides it (this failed on Sundays)
        r = self.client.get(reverse("schedule_board"), {"start": (self.today + timedelta(days=1)).isoformat()})
        self.assertContains(r, 'class="sb-wx"')
        self.assertContains(r, "70% rain")

    def test_crew_get_a_note_when_today_is_risky(self):
        self.visit(days=0, kind="install")
        self.rain = {0: 80}
        self.client.force_login(self.al_user)
        self.assertContains(self.client.get(reverse("myday")), "Weather today: 80% rain")
        self.assertContains(self.client.get(reverse("field_mode")), "Weather today: 80% rain")
        self.rain = {}
        self.weather._cache.clear()
        self.assertNotContains(self.client.get(reverse("myday")), "Weather today")


class OfflinePhotoQueueTests(MyDayBase):
    """The queue itself runs in the phone's browser (checked by hand in a real browser); these check it is wired into the right pages."""
    def test_photo_page_has_the_persistent_queue(self):
        self.client.force_login(get_user_model().objects.create_superuser("q1", password="pw"))
        r = self.client.get(reverse("job_photos", args=[self.job1.pk]))
        self.assertContains(r, "topside-photo-queue")
        self.assertContains(r, "PQ.add(")

    def test_my_day_and_field_mode_upload_waiting_photos(self):
        self.client.force_login(self.al_user)
        for name in ("myday", "field_mode"):
            r = self.client.get(reverse(name))
            self.assertContains(r, 'id="pq-banner"', msg_prefix=name)
            self.assertContains(r, reverse("photo_upload"), msg_prefix=name)
            self.assertContains(r, f"uid: '{self.al_user.pk}'", msg_prefix=name)

    def test_looking_at_someone_elses_day_never_uploads_for_them(self):
        boss = get_user_model().objects.create_superuser("q2", password="pw")
        self.client.force_login(boss)
        self.assertNotContains(self.client.get(reverse("myday"), {"as": self.al.pk}), "pq-banner")
        self.assertNotContains(self.client.get(reverse("field_mode"), {"as": self.al.pk}), "pq-banner")


class VideoClipTests(MyDayBase):
    MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 200

    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("vidboss", password="pw")

    def upload(self, data=None, name="clip.mp4", user=None, **extra):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(user or self.boss)
        body = {"job": self.job1.pk, "video": SimpleUploadedFile(name, self.MP4 if data is None else data, content_type="video/mp4")}
        body.update(extra)
        return self.client.post(reverse("video_upload"), body)

    def test_upload_saves_a_video_that_is_not_a_photo(self):
        r = self.upload(caption="Ridge before")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        v = JobFile.objects.get(job=self.job1)
        self.assertEqual(v.kind, "video")
        self.assertTrue(v.file.name.endswith(".mp4"))
        self.assertEqual(v.caption, "Ridge before")
        from . import photos
        self.assertEqual(photos.job_photos(self.job1).count(), 0)             # never in the photo gallery or reports
        self.assertEqual(photos.job_videos(self.job1).count(), 1)

    def test_poster_becomes_the_thumbnail_and_bad_poster_is_ignored(self):
        import io
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image
        buf = io.BytesIO(); Image.new("RGB", (64, 48), (10, 20, 30)).save(buf, "JPEG")
        self.upload(poster=SimpleUploadedFile("p.jpg", buf.getvalue(), content_type="image/jpeg"))
        self.assertTrue(JobFile.objects.get(kind="video").thumb)
        JobFile.objects.all().delete()
        self.upload(poster=SimpleUploadedFile("p.jpg", b"not an image", content_type="image/jpeg"))
        self.assertFalse(JobFile.objects.get(kind="video").thumb)

    def test_refuses_things_that_are_not_videos_and_oversize_clips(self):
        self.assertIn("not a video", self.upload(data=b"MZ" + b"\x00" * 100, name="run.mp4").json()["error"])
        from . import photos
        with mock.patch.object(photos, "MAX_VIDEO_BYTES", 50):
            self.assertIn("too large", self.upload().json()["error"])
        self.assertEqual(JobFile.objects.count(), 0)

    def test_webm_and_quicktime_are_recognised(self):
        from . import photos
        self.assertEqual(photos.video_kind(b"\x1a\x45\xdf\xa3" + b"\x00" * 12), ".webm")
        self.assertEqual(photos.video_kind(b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 8), ".mov")

    def test_crew_with_a_visit_can_add_and_delete_their_own_within_the_window(self):
        self.visit()
        r = self.upload(user=self.al_user)
        self.assertTrue(r.json()["ok"])
        vid = r.json()["video"]["id"]
        self.assertTrue(r.json()["video"]["can_delete"])
        self.assertTrue(self.client.post(reverse("video_delete", args=[vid])).json()["ok"])
        self.assertEqual(JobFile.objects.count(), 0)

    def test_crew_without_a_visit_cannot_add(self):
        r = self.upload(user=self.al_user)
        self.assertEqual(r.status_code, 403)

    def test_gallery_lists_videos_and_wires_the_recorder(self):
        self.upload()
        r = self.client.get(reverse("job_photos", args=[self.job1.pk]))
        self.assertContains(r, 'id="ph-vid"')
        self.assertContains(r, reverse("video_upload"))
        self.assertEqual(len(r.context["config"]["videos"]), 1)
        self.assertEqual(r.context["config"]["maxVideoSeconds"], 60)

    def test_offline_queue_handles_videos(self):
        self.client.force_login(self.al_user)
        html = self.client.get(reverse("myday")).content.decode()
        self.assertIn(reverse("video_upload"), html)                          # waiting videos upload from My day too
        self.assertIn("r.type === 'video'", html)


class WorkItemTests(MyDayBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("wiboss", password="pw")
        self.v1 = self.visit(days=0, kind="tearoff")
        self.v2 = self.visit(days=1, kind="install")
        from .models import VisitLine
        VisitLine.objects.create(visit=self.v1, description="Tear off north slope", quantity=Decimal("14.00"), unit="squares", done=True)
        VisitLine.objects.create(visit=self.v1, description="Haul debris", sort_order=1)
        VisitLine.objects.create(visit=self.v2, description="Install shingles", quantity=Decimal("24"), unit="squares")

    def test_text_shows_quantity_and_unit_only_when_given(self):
        from .models import VisitLine
        self.assertEqual(VisitLine.objects.get(description="Tear off north slope").text, "Tear off north slope (14 squares)")
        self.assertEqual(VisitLine.objects.get(description="Haul debris").text, "Haul debris")

    def test_visit_page_has_the_work_item_rows(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:core_scheduleentry_change", args=[self.v1.pk]))
        self.assertContains(r, "Work items")
        self.assertContains(r, "Tear off north slope")

    def test_days_section_lists_each_days_work_with_ticks(self):
        from . import job_days
        info = job_days.build(self.job1)
        self.assertEqual([i["text"] for i in info["days"][0]["items"]], ["Tear off north slope (14 squares)", "Haul debris"])
        self.assertTrue(info["days"][0]["items"][0]["done"])
        self.assertEqual([i["text"] for i in info["days"][1]["items"]], ["Install shingles (24 squares)"])

    def test_my_day_shows_work_for_the_visit(self):
        self.client.force_login(self.al_user)
        r = self.client.get(reverse("myday"))
        self.assertContains(r, "Work for this visit")
        self.assertContains(r, "Tear off north slope (14 squares)")

    def test_job_overview_lists_work_under_upcoming_visits(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(r, "Install shingles (24 squares)")

    def test_rain_out_reschedule_carries_only_unfinished_work(self):
        from . import moves
        from .models import VisitLine
        self.v1.status = "rained_out"
        self.v1.save()
        self.client.force_login(self.boss)
        moves.apply_move(self.v1, delta_days=3)               # the same move the schedule board makes
        new = moves.ScheduleEntry.objects.get(rescheduled_from=self.v1)
        self.assertEqual(list(VisitLine.objects.filter(visit=new).values_list("description", flat=True)), ["Haul debris"])

    def test_roles_follow_the_schedule(self):
        from . import roles
        for role in ("owner", "office", "dispatcher", "pm"):
            self.assertIn(("core", "change_visitline"), roles.codenames(role), role)
        self.assertIn(("core", "view_visitline"), roles.codenames("sales"))
        self.assertNotIn(("core", "change_visitline"), roles.codenames("sales"))
        self.assertFalse(any(c.endswith("visitline") for _, c in roles.codenames("laborer")))

    def test_demo_seed_adds_work_once(self):
        from . import demo_seed
        from .models import VisitLine
        VisitLine.objects.all().delete()
        n = demo_seed.add_work_items()
        self.assertGreater(n, 0)
        self.assertEqual(demo_seed.add_work_items(), 0)


class WorkItemTickTests(MyDayBase):
    def setUp(self):
        super().setUp()
        from .models import VisitLine
        self.boss = get_user_model().objects.create_superuser("wiboss2", password="pw")
        self.v1 = self.visit(days=0, kind="tearoff")
        VisitLine.objects.create(visit=self.v1, description="Haul debris", sort_order=1)

    def _item(self, desc="Haul debris"):
        from .models import VisitLine
        return VisitLine.objects.get(description=desc)

    def test_crew_member_on_the_visit_can_tick_and_untick(self):
        item = self._item()
        self.client.force_login(self.al_user)
        r = self.post("visit_item", {"item": item.pk, "done": True})
        self.assertEqual(r.status_code, 200)
        item.refresh_from_db()
        self.assertTrue(item.done)
        r = self.post("visit_item", {"item": item.pk, "done": False})
        item.refresh_from_db()
        self.assertFalse(item.done)

    def test_tick_is_logged_on_the_visit(self):
        from django.contrib.admin.models import LogEntry
        self.client.force_login(self.al_user)
        self.post("visit_item", {"item": self._item().pk, "done": True})
        self.assertTrue(LogEntry.objects.filter(object_id=str(self.v1.pk), change_message__contains="Haul debris").exists())

    def test_crew_not_on_the_visit_is_refused(self):
        User = get_user_model()
        u = User.objects.create_user("cyu", password="pw", is_staff=True)
        self.cy.user = u
        self.cy.save()
        self.client.force_login(u)
        r = self.post("visit_item", {"item": self._item().pk, "done": True})
        self.assertEqual(r.status_code, 403)
        self.assertFalse(self._item().done)

    def test_manager_can_tick_and_bad_input_is_rejected(self):
        self.client.force_login(self.boss)
        self.assertEqual(self.post("visit_item", {"item": self._item().pk, "done": True}).status_code, 200)
        self.assertEqual(self.post("visit_item", {"item": self._item().pk, "done": "yes"}).status_code, 400)
        self.assertEqual(self.post("visit_item", {"item": 999999, "done": True}).status_code, 400)
        self.assertEqual(self.client.get(reverse("visit_item")).status_code, 405)

    def test_my_day_has_tick_buttons(self):
        self.client.force_login(self.al_user)
        r = self.client.get(reverse("myday"))
        self.assertContains(r, 'data-item="%d"' % self._item().pk)
        self.assertContains(r, "data-item-url")

    def test_detail_json_lists_items_and_can_tick(self):
        self.client.force_login(self.boss)
        d = self.client.get(reverse("schedule_entry_detail", args=[self.v1.pk])).json()
        self.assertEqual(d["items"][0]["text"], "Haul debris")
        self.assertTrue(d["can_tick"])


QBO_SAMPLE = '''"Sales by Product/Service Detail"
"Acme Roofing"
"January 1-October 11, 2026"

"Date","Transaction type","Num","Customer","Memo/Description","Product/Service","Qty","Sales price","Amount","Open balance"
"01/05/2026","Invoice","INV-1001","Pat Customer","Job 5001 tear off","Labor","10","$100.00","$1,000.00","$400.00"
"","","","","Architectural shingles","Materials","24","$50.00","$1,200.00",""
"01/09/2026","Invoice","INV-1002","Solo Person","Roof repair","Labor","1","$300.00","$300.00","$0.00"
"01/10/2026","Payment","PMT-7","Pat Customer","Payment","","","","($600.00)",""
"01/11/2026","Invoice","INV-1003","Nobody Known","Gutter","Labor","1","$80.00","$80.00","$80.00"
"Total","","","","","","","","$2,580.00",""
'''


class QuickbooksImportTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.j1 = self.job("scheduled", name="Pat Customer")
        self.j1.job_number = "5001"
        self.j1.save()
        self.j2 = self.job("scheduled", name="Solo Person", address="9 Elm Ct")

    def parse(self, text=QBO_SAMPLE):
        import io
        from . import qbo_import
        return qbo_import.parse(io.StringIO(text))

    def test_title_lines_totals_and_payments_are_skipped_and_blank_cells_continue_the_invoice(self):
        invoices, skipped = self.parse()
        self.assertEqual([i["number"] for i in invoices], ["INV-1001", "INV-1002", "INV-1003"])
        first = invoices[0]
        self.assertEqual(len(first["lines"]), 2)
        self.assertEqual(first["total"], 220000)
        self.assertEqual(first["lines"][0]["unit"], 10000)
        self.assertEqual(first["open"], 40000)
        self.assertEqual(first["date"], "2026-01-05")
        self.assertIn("not an invoice", skipped)

    def test_a_file_without_the_needed_columns_is_refused_plainly(self):
        from . import qbo_import
        with self.assertRaises(qbo_import.QboFileError):
            self.parse("Hello,World\n1,2\n")

    def test_matching_by_job_number_then_by_customer(self):
        from . import qbo_import
        plan = qbo_import.make_plan(self.parse()[0])
        by = {r["number"]: r for r in plan}
        self.assertEqual((by["INV-1001"]["job"], by["INV-1001"]["how"]), (self.j1.pk, "number"))
        self.assertEqual((by["INV-1002"]["job"], by["INV-1002"]["how"]), (self.j2.pk, "customer"))
        self.assertEqual(by["INV-1003"]["status"], "unmatched")

    def test_apply_creates_invoice_lines_and_payment_and_skips_customer_matches_unless_asked(self):
        from . import qbo_import
        from .models import Invoice
        plan = qbo_import.make_plan(self.parse()[0])
        made = qbo_import.apply(plan)
        self.assertEqual(made["invoices"], 1)
        inv = Invoice.objects.get(job=self.j1)
        self.assertEqual(inv.total_cents, 220000)
        self.assertEqual(inv.paid_cents, 180000)
        self.assertEqual(inv.balance_cents, 40000)
        self.assertEqual(inv.source_ref, "INV-1001")
        self.assertFalse(Invoice.objects.filter(job=self.j2).exists())
        made = qbo_import.apply(qbo_import.make_plan(self.parse()[0]), include_customer_matches=True)
        self.assertEqual(Invoice.objects.filter(job=self.j2).count(), 1)

    def test_running_it_twice_does_not_duplicate(self):
        from . import qbo_import
        from .models import Invoice
        qbo_import.apply(qbo_import.make_plan(self.parse()[0]))
        plan = qbo_import.make_plan(self.parse()[0])
        self.assertEqual({r["number"]: r["status"] for r in plan}["INV-1001"], "duplicate")
        qbo_import.apply(plan)
        self.assertEqual(Invoice.objects.filter(job=self.j1).count(), 1)

    def test_page_preview_then_import_through_the_browser_flow(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import Invoice
        self.client.force_login(self.boss)
        r = self.client.post(reverse("qbo_import"), {"report": SimpleUploadedFile("r.csv", QBO_SAMPLE.encode())})
        self.assertContains(r, "matched by job number")
        r = self.client.post(reverse("qbo_import"), {"do": "import", "payments": "1"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Invoice.objects.filter(job=self.j1).count(), 1)
        self.assertEqual(self.client.get(reverse("qbo_import")).status_code, 200)

    def test_only_the_owner_may_open_the_page(self):
        u = get_user_model().objects.create_user("lim", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("qbo_import")).status_code, 403)


QBO_REAL_INV = (
    '"ACME ROOFING, LLC",,,,,,,,,,,,\r\n"Sales by Product/Service Detail",,,,,,,,,,,,\r\n"October 1-12, 2026",,,,,,,,,,,,\r\n\r\n'
    ',Transaction date,Transaction type,Num,Customer full name,Description,Qty,u1,Transaction Qty,u2,Sales price,Amount,Balance\r\n'
    'Discount,,,,,,,,,,,,\r\n'
    ',10/08/2026,Invoice,29000807,"Hayes, Pat and Sam:Gutters 2026.07.16",pmp,1.00,,1.00,,-350.00,-350.00,-350.00\r\n'
    'Total for Discount,,,,,,1.00,,,,,-$350.00,\r\n'
    'Revenue,,,,,,,,,,,,\r\nGutter,,,,,,,,,,,,\r\n'
    ',10/08/2026,Invoice,29000807,"Hayes, Pat and Sam:Gutters 2026.07.16","Acme Roofing will complete the following:\r\n> Remove 200\' of gutter screens\r\n\r\n> Clean out debris",1.00,,1.00,,"1,850.00","1,850.00","2,550.00"\r\n'
    ',10/12/2026,Invoice,46146,"Lee, Dana:Gutters 2026.09.23","Acme Roofing will complete the following:\r\n> New gutter",0.50,,0.50,,"4,355.00","2,177.50","4,727.50"\r\n'
    'Total for Gutter,,,,,,2.50,,,,,"$4,727.50",\r\n'
    'Repair,,,,,,,,,,,,\r\n'
    ',10/02/2026,Invoice,29000836,"Moss, Carl:Repair 2026.09.29",See notes,1.00,,1.00,,199.00,199.00,199.00\r\n'
    'Total for Repair,,,,,,1.00,,,,,"$199.00",\r\n'
    'Unallocated Income,,,,,,,,,,,,\r\n'
    ',10/08/2026,Invoice,28999460-18,"Nobody, The",Re-roof 2025.08.12,1.00,,1.00,,$0.00,$0.00,$0.00\r\n'
    'Total for Unallocated Income,,,,,,1.00,,,,,$0.00,\r\n'
    ',10/02/2026,Invoice,29000836,"Moss, Carl:Repair 2026.09.29",,,,,,,$0.00,$0.00\r\n'
    'TOTAL,,,,,,25.00,,,,,"$35,095.86",\r\n'
)
QBO_REAL_PO = (
    ',"Date","Num","Name","Source Name","Memo","Deliv Date","Qty","Rcv\'d","U/M","Backordered","Amount","Open Balance"\r\n'
    '"Parts",,,,,,,,,,,,\r\n"Labor",,,,,,,,,,,,\r\n'
    '"Roofing Subcontractor (Tear off and replace felt and shingles \u2013 1 layer - _ sq -_...",,,,,,,,,,,,\r\n'
    ',"06/22/2026","13571","Hayes, Pat and Sam:Re-roof 2026.02.10","DC Roofing LLC","Job description: tear off 59 squares","06/22/2026",1,0,,1,14000.00,14000.00\r\n'
    '"Total Roofing Subcontractor (Tear off...)",,,,,,,6,0,,6,34268.00,34268.00\r\n'
    '"P.O. ITEMS",,,,,,,,,,,,\r\n"Fasteners (Fasteners)",,,,,,,,,,,,\r\n'
    ',"09/22/2026","13655","Lee Holdings","ABC Supply","Clamp","09/22/2026",1,0,,1,205.90,205.90\r\n'
    ',"09/22/2026","13655","Lee Holdings:Re-roof 2026.07.30","ABC Supply","Nails","09/22/2026",2,0,,2,370.00,370.00\r\n'
    '"Total Fasteners (Fasteners)",,,,,,,3,0,,3,575.90,575.90\r\n'
    '"TOTAL",,,,,,,22885.81,4.6,,22881.18,866374.52,703569.26\r\n'
)


class QuickbooksRealReportTests(PipelineTestBase):
    """r93: layouts of the real QuickBooks reports (section rows, running Balance, Last-First names, Source Name)."""
    def setUp(self):
        super().setUp()
        self.hayes = self.job("scheduled", name="Pat and Sam Hayes", address="1 Oak St")
        self.hayes.sold_at = date(2026, 7, 16)
        self.hayes.save()
        self.hayes_old = self.job("complete", name="Pat and Sam Hayes", address="1 Oak St")
        self.hayes_old.sold_at = date(2026, 2, 10)
        self.hayes_old.save()

    def parse(self, text=QBO_REAL_INV, mode="invoices"):
        import io
        from . import qbo_import
        return qbo_import.parse(io.StringIO(text, newline=""), mode)

    def test_section_rows_and_totals_are_not_lines_and_totals_are_right(self):
        invs, skipped = self.parse()
        by = {i["number"]: i for i in invs}
        self.assertEqual(by["29000807"]["total"], 150000)           # 1,850 less the 350 discount, the discount on its own section
        self.assertEqual(len(by["29000807"]["lines"]), 2)
        self.assertEqual(by["46146"]["total"], 217750)              # not 4,727.50 (the Total for Gutter row)
        self.assertEqual(by["46146"]["lines"][0]["qty"], "0.50")
        self.assertEqual(by["29000836"]["total"], 19900)
        self.assertGreaterEqual(skipped["section totals"], 4)

    def test_running_balance_column_is_not_taken_as_an_open_balance(self):
        invs, _ = self.parse()
        self.assertTrue(all(i["open"] is None for i in invs))

    def test_zero_dollar_invoice_and_empty_zero_line_are_dropped(self):
        invs, skipped = self.parse()
        self.assertNotIn("28999460-18", [i["number"] for i in invs])
        self.assertEqual(skipped["$0 invoices"], 1)
        self.assertEqual(skipped["empty $0 lines"], 1)

    def test_description_is_one_clean_line_with_section_name(self):
        invs, _ = self.parse()
        text = {i["number"]: i["lines"][-1]["text"] for i in invs}["29000807"]
        self.assertEqual(text, "Gutter - > Remove 200' of gutter screens > Clean out debris")

    def test_last_first_customer_with_job_date_finds_the_right_job(self):
        from . import qbo_import
        plan = {r["number"]: r for r in qbo_import.make_plan(self.parse()[0])}
        r = plan["29000807"]
        self.assertEqual((r["status"], r["how"], r["job"]), ("ready", "date", self.hayes.pk))

    def test_two_jobs_on_the_same_date_are_left_unmatched(self):
        from . import qbo_import
        self.hayes_old.sold_at = date(2026, 7, 16)
        self.hayes_old.save()
        r = {r["number"]: r for r in qbo_import.make_plan(self.parse()[0])}["29000807"]
        self.assertEqual(r["status"], "unmatched")

    def test_date_matches_import_without_ticking_but_name_only_matches_do_not(self):
        from . import qbo_import
        from .models import Invoice
        self.job("lead", name="Dana Lee", address="5 Elm St")
        made = qbo_import.apply(qbo_import.make_plan(self.parse()[0]))
        self.assertEqual(Invoice.objects.filter(job=self.hayes).count(), 1)
        self.assertEqual(made.get("skipped_customer"), 1)        # Lee, Dana: one job, no date match -> only with the box ticked

    def test_purchase_report_uses_source_name_as_vendor_and_name_as_customer(self):
        invs, skipped = self.parse(QBO_REAL_PO, "purchases")
        by = {i["number"]: i for i in invs}
        self.assertEqual((by["13571"]["vendor"], by["13571"]["customer"]), ("DC Roofing LLC", "Hayes, Pat and Sam:Re-roof 2026.02.10"))
        self.assertEqual(by["13655"]["customer"], "Lee Holdings:Re-roof 2026.07.30")       # the line that names the job wins
        self.assertEqual(by["13655"]["total"], 57590)
        self.assertEqual(by["13655"]["lines"][0]["text"], "Fasteners - Clamp")
        from . import qbo_import
        plan = {r["number"]: r for r in qbo_import.make_plan(invs, "purchases")}
        self.assertEqual(plan["13571"]["job"], self.hayes_old.pk)

    def test_windows_text_file_uploads_and_balance_warning_shows(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.boss)
        r = self.client.post(reverse("qbo_import"), {"mode": "purchases", "report": SimpleUploadedFile("po.csv", QBO_REAL_PO.encode("cp1252"))})
        self.assertContains(r, "matched by customer and job date")
        r = self.client.post(reverse("qbo_import"), {"report": SimpleUploadedFile("inv.csv", QBO_REAL_INV.encode())})
        self.assertContains(r, "qbo-no-balance")


QBO_OPEN = (
    '"Open Invoices",,,,,,,,,\r\n"As of October 12, 2026",,,,,,,,,\r\n\r\n'
    ',"Type","Date","Num","P. O. #","Terms","Due Date","Class","Aging","Open Balance"\r\n'
    '"Hayes, Pat and Sam",,,,,,,,,\r\n"Gutter 2026.07.16",,,,,,,,,\r\n'
    ',"Invoice","07/20/2026","29000807",,"Net 30","08/19/2026","Residential","54",400.00\r\n'
    ',"Payment","08/01/2026","1234",,,,,,-100.00\r\n'
    '"Total Gutter 2026.07.16",,,,,,,,,300.00\r\n'
    '"Total Hayes, Pat and Sam",,,,,,,,,300.00\r\n'
    '"Zed Co",,,,,,,,,\r\n,"Invoice","01/01/2026","50001",,,"01/31/2026",,"",90.00\r\n'
)


class QuickbooksOpenInvoiceTests(QuickbooksRealReportTests):
    def owed(self):
        import io
        from . import qbo_import
        return qbo_import.parse_open(io.StringIO(QBO_OPEN, newline=""))

    def test_open_report_reads_invoices_and_counts_unapplied_credits(self):
        owed, info = self.owed()
        self.assertEqual(owed["29000807"], {"open": 40000, "due": "2026-08-19"})
        self.assertEqual(info["unapplied_n"], 1)
        self.assertEqual(info["unapplied_cents"], -10000)
        self.assertEqual(info["invoices_n"], 2)

    def test_not_on_the_open_list_means_paid_and_partial_is_the_difference(self):
        from . import qbo_import
        plan = qbo_import.make_plan(self.parse()[0])
        qbo_import.apply_open(plan, self.owed()[0])
        by = {r["number"]: r for r in plan}
        self.assertEqual(by["29000807"]["open"], 40000)             # total 1,500.00, owes 400.00
        self.assertEqual(by["46146"]["open"], 0)                    # not on the list: paid in full
        s = qbo_import.summarize(plan)
        self.assertEqual(s["partly_n"], 1)

    def test_apply_records_the_payment_and_balance(self):
        from . import qbo_import
        from .models import Invoice
        plan = qbo_import.make_plan(self.parse()[0])
        qbo_import.apply_open(plan, self.owed()[0])
        qbo_import.apply(plan)
        inv = Invoice.objects.get(job=self.hayes, source_ref="29000807")
        self.assertEqual(inv.payments.get().amount_cents, 110000)
        self.assertEqual(inv.balance_cents, 40000)

    def test_second_import_adds_payments_to_invoices_already_brought_in_without_any(self):
        from . import qbo_import
        from .models import Invoice
        qbo_import.apply(qbo_import.make_plan(self.parse()[0]))
        inv = Invoice.objects.get(job=self.hayes, source_ref="29000807")
        self.assertEqual(inv.payments.count(), 0)
        plan = qbo_import.make_plan(self.parse()[0])
        qbo_import.apply_open(plan, self.owed()[0])
        made = qbo_import.apply(plan)
        self.assertEqual(made["duplicates"], 1)
        self.assertEqual(inv.payments.count(), 1)
        qbo_import.apply(plan)                                      # and a third time changes nothing
        self.assertEqual(inv.payments.count(), 1)

    def test_page_takes_both_files_and_shows_paid_counts(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.boss)
        r = self.client.post(reverse("qbo_import"), {"report": SimpleUploadedFile("inv.csv", QBO_REAL_INV.encode()),
                                                     "open_report": SimpleUploadedFile("open.csv", QBO_OPEN.encode())})
        self.assertContains(r, "qbo-paid-stats")
        self.assertContains(r, "not applied to any invoice")
        self.assertContains(r, "50001")                             # owed in QuickBooks but nothing to attach it to
        self.assertNotContains(r, "qbo-no-balance")

    def test_wrong_file_as_open_report_is_explained(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.boss)
        r = self.client.post(reverse("qbo_import"), {"report": SimpleUploadedFile("inv.csv", QBO_REAL_INV.encode()),
                                                     "open_report": SimpleUploadedFile("x.csv", QBO_REAL_INV.encode())}, follow=True)
        self.assertContains(r, "doesn")
        self.assertContains(r, "Open Invoices")


QBO_JOBCOST = (
    '"ACME ROOFING, LLC",,,\r\n"Job Profitability Summary",,,\r\n\r\n'
    ',"Act. Cost","Act. Revenue","($) Diff."\r\n'
    '"Hayes, Pat and Sam","","",\r\n'
    '"Gutter 2026.07.16",1200.50,1500.00,299.50\r\n'
    '"Re-roof 2026.02.10",9000.00,14000.00,5000.00\r\n'
    '"Total Hayes, Pat and Sam",10200.50,15500.00,5299.50\r\n'
    '"Alessi Keyes","","",\r\n"NLR Station","","",\r\n'
    '"General 2024.07.31 Panels",500.00,900.00,400.00\r\n'
    '"Total NLR Station",500.00,900.00,400.00\r\n'
    '"Total Alessi Keyes",500.00,900.00,400.00\r\n'
    '"Zed Co","","",\r\n"Callback 2026.03.09",0.00,0.00,0.00\r\n"Total Zed Co",0.00,0.00,0.00\r\n'
    '"TOTAL",10700.50,16400.00,5699.50\r\n'
)


class QuickbooksJobCostTests(QuickbooksRealReportTests):
    def rows(self):
        import io
        from . import qbo_import
        return qbo_import.parse_jobcost(io.StringIO(QBO_JOBCOST, newline=""))

    def test_parse_nests_customers_and_skips_totals_and_zero_cost(self):
        rows, skipped = self.rows()
        self.assertEqual([r["customer"] for r in rows], ["Hayes, Pat and Sam:Gutter 2026.07.16", "Hayes, Pat and Sam:Re-roof 2026.02.10",
                                                         "Alessi Keyes:NLR Station:General 2024.07.31 Panels"])
        self.assertEqual(rows[0]["total"], 120050)
        self.assertEqual(skipped["jobs with no cost"], 1)

    def test_wrong_file_is_explained(self):
        import io
        from . import qbo_import
        with self.assertRaises(qbo_import.QboFileError):
            qbo_import.parse_jobcost(io.StringIO(QBO_REAL_INV, newline=""))

    def test_matches_by_customer_and_job_date_and_applies_cost(self):
        from . import qbo_import
        plan = qbo_import.make_plan(self.rows()[0], "jobcost")
        by = {r["number"]: r for r in plan}
        self.assertEqual((by["Gutter 2026.07.16"]["status"], by["Gutter 2026.07.16"]["how"], by["Gutter 2026.07.16"]["job"]), ("ready", "date", self.hayes.pk))
        self.assertEqual(by["Re-roof 2026.02.10"]["job"], self.hayes_old.pk)
        self.assertEqual(by["General 2024.07.31 Panels"]["status"], "unmatched")
        made = qbo_import.apply(plan)
        self.assertEqual((made["jobs"], made["cents"]), (2, 1020050))
        self.hayes.refresh_from_db()
        self.assertEqual(self.hayes.qbo_cost_cents, 120050)
        qbo_import.apply(plan)                                          # again: replaced, not added
        self.hayes.refresh_from_db()
        self.assertEqual(self.hayes.qbo_cost_cents, 120050)

    def test_quickbooks_cost_replaces_tracked_cost_in_job_summary_and_profit_report(self):
        from . import qbo_import, profit
        self.hayes.contract_total_cents = 150000
        self.hayes.hcp_id = "hcp-1"
        self.hayes.completed_at = date.today()
        self.hayes.save()
        self.assertNotIn(self.hayes.pk, [r["id"] for r in profit.build({"period": "all"})["rows"]])     # imported job, no costs known
        qbo_import.apply(qbo_import.make_plan(self.rows()[0], "jobcost"))
        self.hayes.refresh_from_db()
        s = self.hayes.cost_summary()
        self.assertEqual((s["total_cost_cents"], s["margin_cents"]), (120050, 29950))
        row = next(r for r in profit.build({"period": "all"})["rows"] if r["id"] == self.hayes.pk)
        self.assertEqual((row["cost"], row["margin"], row["qbo"]), (120050, 29950, True))

    def test_job_form_says_where_the_cost_came_from(self):
        from . import qbo_import
        qbo_import.apply(qbo_import.make_plan(self.rows()[0], "jobcost"))
        from django.contrib import admin
        self.hayes.refresh_from_db()
        text = str(admin.site._registry[type(self.hayes)].cost_summary_display(self.hayes))
        self.assertIn("figure from QuickBooks", text)
        self.assertIn("$1,200.50", text)

    def test_page_reads_the_file_and_imports(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.boss)
        r = self.client.post(reverse("qbo_import"), {"mode": "jobcost", "report": SimpleUploadedFile("jp.csv", QBO_JOBCOST.encode())})
        self.assertContains(r, "jobs with a cost")
        self.assertContains(r, "Gutter 2026.07.16")
        r = self.client.post(reverse("qbo_import"), {"do": "import"}, follow=True)
        self.assertContains(r, "QuickBooks cost set on 2 jobs")


QBO_DETAIL_REROOF = (
    ',"Act. Cost","Act. Revenue","($) Diff."\r\n"Parts","","",\r\n"Labor","","",\r\n'
    '"Roofing Subcontractor (Tear off and replace)",18225.00,0.00,-18225.00\r\n"Total Labor",18225.00,0.00,-18225.00\r\n'
    '"P.O. ITEMS","","",\r\n"Delivery (Delivery)",50.00,0.00,-50.00\r\n"Metal Roofing (Metal Roofing)",11432.00,0.00,-11432.00\r\n'
    '"Sales Tax (Sales Tax)",1170.41,0.00,-1170.41\r\n"Total P.O. ITEMS",12652.41,0.00,-12652.41\r\n"Total Parts",30877.41,0.00,-30877.41\r\n'
    '"Service","","",\r\n"Payroll",1143.39,0.00,-1143.39\r\n"Revenue","","",\r\n"Re-Roof",0.00,56934.00,56934.00\r\n"Total Revenue",0.00,56934.00,56934.00\r\n'
    '"Total Service",1143.39,56934.00,55790.61\r\n"Other Charges","","",\r\n"Credit Card Fee (Credit Card Fee)",1877.04,1708.02,-169.02\r\n'
    '"Total Other Charges",1877.04,1708.02,-169.02\r\n"TOTAL",33897.84,58642.02,24744.18\r\n'
)


class QuickbooksJobDetailTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.j = self.job("scheduled", name="Pat Hayes", address="1 Oak St")
        self.j.contract_total_cents = 5693400
        self.j.save()

    def parse(self, text=QBO_DETAIL_REROOF):
        import io
        from . import qbo_detail
        return qbo_detail.parse(io.StringIO(text, newline=""))

    def test_pieces_are_sorted_and_add_up_to_the_total(self):
        d = self.parse()
        self.assertEqual((d["subs"], d["materials"], d["labor"], d["fees"]), (1822500, 1265241, 114339, 187704))
        self.assertEqual(d["other"], 0)
        self.assertEqual(d["cost"], 3389784)
        self.assertEqual((d["revenue"], d["fee_revenue"]), (5693400, 170802))

    def test_anything_unexplained_lands_in_other(self):
        d = self.parse(QBO_DETAIL_REROOF.replace('"TOTAL",33897.84', '"TOTAL",34000.00'))
        self.assertEqual(d["other"], 10216)

    def test_wrong_file_is_explained(self):
        from . import qbo_detail, qbo_import
        import io
        with self.assertRaises(qbo_import.QboFileError):
            qbo_detail.parse(io.StringIO(QBO_OPEN, newline=""))

    def save(self, counted=False):
        from .models import BrandSettings
        BrandSettings.objects.update_or_create(pk=1, defaults={"card_fees_in_margin": counted})
        d = self.parse()
        self.j.qbo_cost_cents, self.j.qbo_detail = d["cost"], {k: d[k] for k in ("materials", "subs", "labor", "fees", "other", "revenue", "fee_revenue")}
        self.j.save()

    def test_card_fees_are_left_out_of_margin_unless_branding_says_to_count_them(self):
        self.save(counted=False)
        s = self.j.cost_summary()
        self.assertEqual(s["total_cost_cents"], 3389784 - 187704)
        self.assertEqual((s["materials_cents"], s["sub_labor_cents"], s["in_house_labor_cents"]), (1265241, 1822500, 114339))
        self.assertEqual(s["margin_cents"], 5693400 - (3389784 - 187704))
        self.save(counted=True)
        self.assertEqual(self.j.cost_summary()["total_cost_cents"], 3389784)

    def test_profit_report_uses_the_split_and_the_same_total(self):
        from . import profit
        self.save()
        self.j.completed_at = date.today()
        self.j.save()
        row = next(r for r in profit.build({"period": "all"})["rows"] if r["id"] == self.j.pk)
        self.assertEqual((row["materials"], row["subs"], row["labor"], row["cost"]), (1265241, 1822500, 114339, 3389784 - 187704))

    def test_page_previews_then_saves_then_can_clear(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.boss)
        url = reverse("qbo_job_detail", args=[self.j.pk])
        r = self.client.post(url, {"report": SimpleUploadedFile("d.csv", QBO_DETAIL_REROOF.encode())})
        self.assertContains(r, "qbo-detail-preview")
        self.assertContains(r, "left out")
        self.j.refresh_from_db()
        self.assertIsNone(self.j.qbo_cost_cents)                      # a preview changes nothing
        r = self.client.post(url, {"do": "save"}, follow=True)
        self.assertContains(r, "Saved: this job")
        self.j.refresh_from_db()
        self.assertEqual((self.j.qbo_cost_cents, self.j.qbo_detail["subs"]), (3389784, 1822500))
        self.assertContains(self.client.get(reverse("job_overview", args=[self.j.pk])), "subcontractors $18,225.00")
        self.client.post(url, {"do": "clear"})
        self.j.refresh_from_db()
        self.assertIsNone(self.j.qbo_cost_cents)

    def test_only_people_who_see_costs_and_edit_jobs_may_use_it(self):
        from django.contrib.auth.models import Permission, User
        u = User.objects.create_user("viewer95", password="x", is_staff=True)
        u.groups.clear()
        u.user_permissions.add(Permission.objects.get(codename="view_job"))
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("qbo_job_detail", args=[self.j.pk])).status_code, 403)


QBO_PO_SAMPLE = '''"Purchases by Vendor Detail"

"Date","Transaction type","Num","Vendor","Customer","Memo/Description","Qty","Rate","Amount"
"02/01/2026","Purchase Order","PO-77","ABC Supply","Pat Customer","Job 5001 shingles","24","$30.00","$720.00"
"","","","","","Underlayment","4","$50.00","$200.00"
"02/02/2026","Bill","B-9","ABC Supply","","Misc","1","$25.00","$25.00"
"02/03/2026","Invoice","X-1","Someone","","not a purchase","1","$5.00","$5.00"
'''


class QuickbooksPurchaseImportTests(PipelineTestBase):
    def test_purchase_orders_become_delivered_material_orders_on_the_matched_job(self):
        import io
        from . import qbo_import
        from .models import MaterialOrder
        j = self.job("scheduled", name="Pat Customer")
        j.job_number = "5001"
        j.save()
        invoices, skipped = qbo_import.parse(io.StringIO(QBO_PO_SAMPLE), "purchases")
        self.assertEqual([i["number"] for i in invoices], ["PO-77", "B-9"])
        self.assertEqual(invoices[0]["vendor"], "ABC Supply")
        plan = qbo_import.make_plan(invoices, "purchases")
        self.assertEqual({r["number"]: r["status"] for r in plan}, {"PO-77": "ready", "B-9": "unmatched"})
        made = qbo_import.apply(plan)
        self.assertEqual((made["orders"], made["lines"]), (1, 2))
        order = MaterialOrder.objects.get(job=j)
        self.assertEqual(order.supplier.name, "ABC Supply")
        self.assertEqual(order.status, "placed")
        self.assertIsNone(order.delivery_date)
        self.assertEqual(sum(int(l.quantity * l.unit_cost_cents) for l in order.lines.all()), 92000)
        again = qbo_import.make_plan(invoices, "purchases")
        self.assertEqual({r["number"]: r["status"] for r in again}["PO-77"], "duplicate")

    def test_page_offers_both_report_kinds(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("qbo_import")), "Purchase orders and bills")


class MapLocationsTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        from . import map_locations
        self.ml = map_locations
        self.a = self.job("scheduled", name="A Person", address="1 Oak St").site
        self.b = self.job("scheduled", name="B Person", address="2 Oak St").site
        self.c = self.job("scheduled", name="C Person", address="3 Oak St").site
        self.c.latitude, self.c.longitude = 35.0, -92.0
        self.c.save()

    def test_counts_and_run_locates_only_the_missing_and_lists_misses(self):
        from decimal import Decimal
        self.assertEqual((self.ml.counts()["missing"], self.ml.counts()["located"]), (2, 1))

        def fake(address):
            return (Decimal("35.1"), Decimal("-92.4")) if "1 Oak" in address else None
        with mock.patch("core.geocoding.geocode_address", fake):
            found, missed = self.ml.run(pause=0)
        self.assertEqual((found, missed), (1, [self.b.pk]))
        self.a.refresh_from_db()
        self.assertEqual(float(self.a.latitude), 35.1)
        self.assertEqual(self.ml.counts()["missing"], 1)
        self.assertFalse(self.ml.is_running())
        self.assertEqual([p.pk for p in self.ml.missed_properties()], [self.b.pk])

    def test_page_start_and_status_are_owner_only(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("map_locations")), 'id="ml-located">1<')
        with mock.patch("core.map_locations.threading.Thread") as t:
            self.client.post(reverse("map_locations"))
        t.return_value.start.assert_called_once()
        self.ml._state["running"] = False
        data = self.client.get(reverse("map_locations_status")).json()
        self.assertEqual((data["total"], data["missing"]), (3, 2))
        u = get_user_model().objects.create_user("lim2", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("map_locations")).status_code, 403)

    def test_nothing_to_do_says_so(self):
        self.a.latitude = self.a.longitude = self.b.latitude = self.b.longitude = 35
        self.a.save(); self.b.save()
        self.assertIn("already has", self.ml.start())


class ForcedPasswordChangeTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        from . import middleware
        self.mw = middleware
        self.u = get_user_model().objects.create_user("newbie", password="Temp-pass-123", is_staff=True)
        self.u.groups.add(*self.boss.groups.all())
        self.mw.require(self.u)
        self.client.force_login(self.u)

    def test_everything_redirects_to_the_password_page_until_it_is_changed(self):
        change = reverse("admin:password_change")
        for name in ("admin:index", "dashboard"):
            r = self.client.get(reverse(name))
            self.assertRedirects(r, change, fetch_redirect_response=False)
        self.assertEqual(self.client.get(change).status_code, 200)
        self.assertEqual(self.client.post(reverse("visit_item"), "{}", content_type="application/json").status_code, 302)

    def test_changing_the_password_lifts_it(self):
        r = self.client.post(reverse("admin:password_change"), {"old_password": "Temp-pass-123", "new_password1": "Brand-new-pw-9876", "new_password2": "Brand-new-pw-9876"})
        self.assertRedirects(r, reverse("admin:password_change_done"), fetch_redirect_response=False)
        self.assertTrue(self.mw.must_change(self.u))             # not lifted until the confirmation page is reached
        self.assertEqual(self.client.get(reverse("admin:password_change_done")).status_code, 200)
        self.assertFalse(self.mw.must_change(self.u))
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        self.u.refresh_from_db()
        self.assertTrue(self.u.check_password("Brand-new-pw-9876"))

    def test_people_without_the_flag_are_untouched_and_logout_always_works(self):
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        self.client.force_login(self.u)
        self.assertEqual(self.client.post(reverse("admin:logout")).status_code, 200)

    def test_adding_an_employee_with_a_login_sets_it(self):
        from .models import Employee
        emp = Employee.objects.create(name="Fresh Hire", role="laborer")
        user = get_user_model().objects.create_user("fresh", password="x", is_staff=True)
        self.assertFalse(self.mw.must_change(user))
        self.mw.require(user)
        self.assertTrue(self.mw.must_change(user))
        self.mw.require(user, False)
        self.assertFalse(self.mw.must_change(user))

    def test_user_list_action_sets_it(self):
        self.client.force_login(self.boss)
        target = get_user_model().objects.create_user("other", password="x", is_staff=True)
        self.client.post(reverse("admin:auth_user_changelist"), {"action": "require_new_password", "_selected_action": [target.pk]})
        self.assertTrue(self.mw.must_change(target))

    def test_an_owner_resetting_someone_elses_password_sets_it(self):
        self.client.force_login(self.boss)
        target = get_user_model().objects.create_user("other2", password="x", is_staff=True)
        r = self.client.post(reverse("admin:auth_user_password_change", args=[target.pk]), {"password1": "Reset-by-owner-5555", "password2": "Reset-by-owner-5555"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(self.mw.must_change(target))


class EmployeeLoginScreenTests(PipelineTestBase):
    def test_add_form_leads_with_the_sign_in_box_ticked_and_hides_the_user_dropdown(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:core_employee_add"))
        self.assertContains(r, "This person signs in to the app")
        self.assertContains(r, 'name="create_login"')
        self.assertContains(r, "checked")
        self.assertNotContains(r, 'name="user"')
        html = r.content.decode()
        self.assertLess(html.index("create_login"), html.index('name="name"'))

    def test_edit_form_still_offers_the_existing_login_choice(self):
        emp = Employee.objects.create(name="Old Hand", role="laborer")
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("admin:core_employee_change", args=[emp.pk])), 'name="user"')

    def test_users_list_shows_the_employee_or_a_warning(self):
        User = get_user_model()
        linked = User.objects.create_user("linked", password="x", is_staff=True)
        User.objects.create_user("lonely", password="x", is_staff=True)
        Employee.objects.create(name="Lin Ked", role="laborer", user=linked)
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:auth_user_changelist"))
        self.assertContains(r, "Lin Ked")
        self.assertContains(r, "No employee")

    def test_user_add_page_points_to_employees_and_saving_warns_when_unlinked(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:auth_user_add"))
        self.assertContains(r, "Most people should be added from")
        r = self.client.post(reverse("admin:auth_user_add"), {"username": "solo", "password1": "Strong-pass-8812", "password2": "Strong-pass-8812"}, follow=True)
        self.assertContains(r, "has a sign-in but no employee record")


class FieldClockAndSearchTests(MyDayBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.al_user)

    def test_clock_in_button_for_each_of_todays_visits_then_clock_out_with_break(self):
        v = self.visit()
        r = self.client.get(reverse("field_mode"))
        self.assertContains(r, f'data-job="{self.job1.pk}" data-visit="{v.pk}"')
        self.assertNotContains(r, 'fm-big out"')
        self.assertEqual(self.post("myday_clock", {"action": "in", "job": self.job1.pk, "visit": v.pk}).status_code, 200)
        r = self.client.get(reverse("field_mode"))
        self.assertContains(r, 'fm-big out"')
        self.assertContains(r, "Clocked in on this job")
        self.assertContains(r, 'id="fm-break"')
        self.assertNotContains(r, f'data-job="{self.job1.pk}" data-visit="{v.pk}"')

    def test_view_as_shows_no_clock_buttons(self):
        self.visit()
        boss = get_user_model().objects.create_superuser("boss73", password="pw")
        self.client.force_login(boss)
        r = self.client.get(reverse("field_mode"), {"as": self.al.pk})
        self.assertNotContains(r, "Clock in here")
        self.assertNotContains(r, 'id="fm-q"')

    def test_search_finds_open_jobs_by_name_street_and_number_but_not_closed_ones(self):
        self.job2.job_number = "7788"
        self.job2.save()
        closed = self.job("paid", name="Zed Closed", address="1 Done Rd")
        url = reverse("field_job_search")
        names = lambda q: [j["customer"] for j in self.client.get(url, {"q": q}).json()["jobs"]]
        self.assertEqual(names("hayes"), ["Hayes"])
        self.assertEqual(names("elm"), ["Lee"])
        self.assertEqual(names("7788"), ["Lee"])
        self.assertEqual(names("zed"), [])
        self.assertEqual(names("h"), [])                      # too short
        self.assertEqual(names("lee elm"), ["Lee"])            # every word must match
        hit = self.client.get(url, {"q": "hayes"}).json()["jobs"][0]
        self.assertIn("google.com/maps", hit["maps_url"])

    def test_search_needs_a_linked_employee(self):
        u = get_user_model().objects.create_user("nolink3", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("field_job_search"), {"q": "hayes"}).status_code, 403)

    def test_clocking_in_on_a_searched_job_works_without_a_visit(self):
        r = self.post("myday_clock", {"action": "in", "job": self.job2.pk})
        self.assertEqual(r.status_code, 200)
        self.assertContains(self.client.get(reverse("field_mode")), 'fm-big out"')

    def test_search_box_is_on_the_page(self):
        r = self.client.get(reverse("field_mode"))
        self.assertContains(r, 'id="fm-q"')
        self.assertContains(r, reverse("field_job_search"))


class CrewLeadSeesTheirCrewTests(MyDayBase):
    def setUp(self):
        super().setUp()
        User = get_user_model()
        self.lead_user = User.objects.create_user("lee", password="pw", is_staff=True)
        self.lead.user = self.lead_user
        self.lead.save()
        self.visit(kind="tearoff")                                           # Crew A: Lee leads, Al and Bo are members
        self.visit(job=self.job2, kind="install", crew=None, named=[self.cy])  # Cy is on Crew B, not Lee's crew
        self.client.force_login(self.lead_user)

    def test_scope_is_the_crew_the_person_leads_and_managers_see_all(self):
        self.assertEqual(myday.peek_scope(self.lead_user), {self.al.pk, self.bo.pk})
        self.assertIsNone(myday.peek_scope(self.boss))
        self.assertEqual(myday.peek_scope(self.al_user), set())               # a plain crew member sees nobody else

    def test_inactive_crew_does_not_count(self):
        self.crew.active = False
        self.crew.save()
        self.assertEqual(myday.peek_scope(self.lead_user), set())

    def test_crew_days_page_lists_only_their_crew_and_is_called_my_crew(self):
        r = self.client.get(reverse("crew_days"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "My crew")
        self.assertContains(r, "Al Laborer")
        self.assertContains(r, "Bo Laborer")
        self.assertNotContains(r, "Cy Other")
        self.assertContains(self.client.get(reverse("myday")), reverse("crew_days"))   # sidebar entry

    def test_lead_can_open_a_members_day_read_only_but_not_someone_elses(self):
        r = self.client.get(reverse("myday"), {"as": self.al.pk})
        self.assertContains(r, "Al Laborer&rsquo;s day")
        self.assertContains(r, "read-only")
        r = self.client.get(reverse("myday"), {"as": self.cy.pk})
        self.assertNotContains(r, "Cy Other&rsquo;s day")
        r = self.client.get(reverse("field_mode"), {"as": self.cy.pk})
        self.assertNotContains(r, "Viewing Cy Other")
        self.assertContains(self.client.get(reverse("field_mode"), {"as": self.bo.pk}), "Viewing Bo Laborer")

    def test_the_dropdown_only_offers_their_crew(self):
        r = self.client.get(reverse("myday"))
        self.assertContains(r, "Al Laborer")
        self.assertNotContains(r, "Cy Other")

    def test_a_plain_crew_member_still_gets_403_and_no_link(self):
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get(reverse("crew_days")).status_code, 403)
        self.assertNotContains(self.client.get(reverse("myday")), 'href="' + reverse("crew_days") + '"')
        self.assertNotContains(self.client.get(reverse("myday"), {"as": self.bo.pk}), "Bo Laborer&rsquo;s day")


class EstimateFlowTests(DashboardBase):
    def setUp(self):
        super().setUp()
        from .models import Estimate, EstimateLine
        self.j = self.job("scheduled", name="Pat Hayes")
        self.e = Estimate.objects.create(job=self.j, version=1)
        EstimateLine.objects.create(estimate=self.e, description="Shingles", quantity=1, unit_price_cents=500000)
        self.overview = reverse("job_overview", args=[self.j.pk])
        self.edit = reverse("admin:core_estimate_change", args=[self.e.pk])

    def test_overview_lists_estimates_with_open_print_and_new(self):
        html = self.client.get(self.overview).content.decode()
        self.assertIn(self.edit, html)
        self.assertIn(reverse("estimate_print", args=[self.e.pk]), html)
        self.assertIn("Open and edit lines", html)
        self.assertIn("$5,000.00", html)
        self.assertIn(reverse("admin:core_estimate_add") + f"?job={self.j.pk}&amp;version=2", html.replace("&version", "&amp;version"))

    def test_limited_login_gets_no_estimate_links(self):
        self.limited_user("view_job")
        html = self.client.get(self.overview).content.decode()
        self.assertNotIn(self.edit, html)
        self.assertNotIn("+ New estimate", html)

    def test_new_estimate_form_is_prefilled_and_save_stays_on_it(self):
        r = self.client.get(reverse("admin:core_estimate_add") + f"?job={self.j.pk}&version=2")
        self.assertEqual(r.context["adminform"].form.initial.get("version"), "2")
        post = {"job": self.j.pk, "version": 2, "tier": "single", "status": "draft", "tax_rate": "0", "notes": "", "_save": "1",
                "lines-TOTAL_FORMS": 0, "lines-INITIAL_FORMS": 0, "lines-MIN_NUM_FORMS": 0, "lines-MAX_NUM_FORMS": 1000}
        from .models import Estimate
        prefix = [fs.formset.prefix for fs in r.context["inline_admin_formsets"]][0]
        post = {k.replace("lines-", prefix + "-"): v for k, v in post.items()}
        r = self.client.post(reverse("admin:core_estimate_add"), post)
        new = Estimate.objects.get(job=self.j, version=2)
        self.assertRedirects(r, reverse("admin:core_estimate_change", args=[new.pk]), fetch_redirect_response=False)

    def test_change_page_has_back_to_job_and_save_returns_to_job(self):
        html = self.client.get(self.edit).content.decode()
        self.assertIn(self.overview, html)
        r = self.client.get(self.edit)
        prefix = [fs.formset.prefix for fs in r.context["inline_admin_formsets"]][0]
        post = {"job": self.j.pk, "version": 1, "tier": "single", "status": "sent", "tax_rate": "0", "notes": "", "_save": "1",
                f"{prefix}-TOTAL_FORMS": 0, f"{prefix}-INITIAL_FORMS": 0, f"{prefix}-MIN_NUM_FORMS": 0, f"{prefix}-MAX_NUM_FORMS": 1000}
        r = self.client.post(self.edit, post)
        self.assertRedirects(r, self.overview, fetch_redirect_response=False)

    def test_list_shows_customer_address_and_open_and_print(self):
        html = self.client.get(reverse("admin:core_estimate_changelist")).content.decode()
        for want in ("Pat Hayes", self.j.site.address, self.edit, reverse("estimate_print", args=[self.e.pk])):
            self.assertIn(want, html)
        r = self.client.get(reverse("admin:core_estimate_changelist") + "?q=Hayes")
        self.assertContains(r, self.edit)

    def test_job_tab_is_a_read_only_list_with_open_link(self):
        r = self.client.get(reverse("admin:core_job_change", args=[self.j.pk]) + "?edit=1")
        self.assertContains(r, self.edit)
        self.assertContains(r, "Open estimate v1")


class EstimateWorkflowTests(DashboardBase):
    """r90: copy as a new version, mark accepted by staff, margin, price-book fill."""
    def setUp(self):
        super().setUp()
        from .models import Estimate, EstimateLine, PriceBookItem
        self.j = self.job("estimate", name="Pat Hayes")
        self.item = PriceBookItem.objects.create(name="Architectural shingles", unit="sq", cost_cents=9000, price_cents=15000)
        self.good = Estimate.objects.create(job=self.j, version=1, tier="good", tax_rate="0.0800", notes="Good notes")
        self.best = Estimate.objects.create(job=self.j, version=1, tier="best")
        EstimateLine.objects.create(estimate=self.good, price_book_item=self.item, description="Shingles", quantity=10, unit_price_cents=15000, unit_cost_cents=9000)
        EstimateLine.objects.create(estimate=self.best, description="Premium", quantity=1, unit_price_cents=900000, unit_cost_cents=500000)
        self.Estimate = Estimate

    def accept(self, est, **post):
        data = {"how": "paper", "signer": "Pat Hayes", "deposit": "0", **post}
        return self.client.post(reverse("estimate_accept", args=[est.pk]), data)

    def test_copy_makes_next_version_drafts_of_every_option(self):
        self.good.status = "sent"
        self.good.save()
        self.client.post(reverse("estimate_copy", args=[self.good.pk]))
        new = self.Estimate.objects.filter(job=self.j, version=2)
        self.assertEqual(sorted(e.tier for e in new), ["best", "good"])
        g = new.get(tier="good")
        self.assertEqual((g.status, g.notes, str(g.tax_rate), g.share_token), ("draft", "Good notes", "0.0800", None))
        line = g.lines.get()
        self.assertEqual((line.quantity, line.unit_price_cents, line.unit_cost_cents, line.price_book_item_id), (10, 15000, 9000, self.item.pk))
        self.assertEqual(self.good.lines.count(), 1)            # the old one is untouched

    def test_copy_page_asks_first_and_get_changes_nothing(self):
        r = self.client.get(reverse("estimate_copy", args=[self.good.pk]))
        self.assertContains(r, "version 2")
        self.assertFalse(self.Estimate.objects.filter(version=2).exists())

    def test_staff_accept_sets_job_contract_note_and_declines_others(self):
        r = self.accept(self.good)
        self.assertEqual(r.status_code, 302)
        self.j.refresh_from_db()
        self.good.refresh_from_db()
        self.best.refresh_from_db()
        self.assertEqual(self.j.contract_total_cents, 162000)   # 150,000 + 8% tax -> $1,620.00
        self.assertIsNotNone(self.j.sold_at)
        self.assertEqual(self.j.stage.key, "contracted")
        self.assertEqual((self.good.status, self.best.status), ("accepted", "declined"))
        self.assertEqual(self.good.accepted_total_cents, 162000)
        self.assertEqual(self.j.contracts.count(), 1)
        self.assertTrue(self.j.notes.filter(body__contains="marked the Good option accepted").exists())

    def test_deposit_invoice_is_a_draft_for_the_percent(self):
        self.accept(self.good, deposit="30")
        inv = self.j.invoices.get()
        self.assertEqual((inv.kind, inv.status), ("deposit", "draft"))
        self.assertEqual(inv.total_cents, 48600)

    def test_cannot_accept_twice_or_an_empty_or_zero_estimate(self):
        self.accept(self.good)
        self.assertContains(self.accept(self.best), "already accepted")
        empty = self.Estimate.objects.create(job=self.j, version=3)
        self.assertContains(self.accept(empty), "no line items")

    def test_bad_input_is_refused_and_nothing_changes(self):
        self.assertContains(self.accept(self.good, how="nope"), "Choose how")
        self.assertContains(self.accept(self.good, deposit="150"), "0 to 100")
        self.assertContains(self.accept(self.good, deposit="abc"), "0 to 100")
        self.good.refresh_from_db()
        self.assertEqual(self.good.status, "draft")

    def test_login_without_change_permission_is_refused(self):
        self.limited_user("view_estimate")
        self.assertEqual(self.accept(self.good).status_code, 403)
        self.assertEqual(self.client.post(reverse("estimate_copy", args=[self.good.pk])).status_code, 403)
        self.good.refresh_from_db()
        self.assertEqual(self.good.status, "draft")

    def test_deposit_ignored_without_permission_to_add_invoices(self):
        self.limited_user("view_estimate", "change_estimate", "view_job", "change_job")
        self.accept(self.good, deposit="50")
        self.assertEqual(self.j.invoices.count(), 0)

    def test_margin_shown_to_cost_viewers_only(self):
        url = reverse("admin:core_estimate_change", args=[self.good.pk])
        self.assertContains(self.client.get(url), "Margin $600.00 (40%")
        self.limited_user("view_estimate", "change_estimate")
        self.assertNotContains(self.client.get(url), "Margin $")
        self.assertNotContains(self.client.get(reverse("admin:core_estimate_changelist")), "<th class=\"column-margin_col")

    def test_estimate_page_links_to_the_workflow(self):
        html = self.client.get(reverse("admin:core_estimate_change", args=[self.good.pk])).content.decode()
        self.assertIn(reverse("estimate_accept", args=[self.good.pk]), html)
        self.assertIn(reverse("estimate_copy", args=[self.good.pk]), html)
        self.assertIn("core/estimate_lines.js", html)

    def test_pricebook_lookup(self):
        d = self.client.get(reverse("pricebook_item", args=[self.item.pk])).json()
        self.assertEqual(d, {"description": "Architectural shingles", "price_cents": 15000, "cost_cents": 9000})
        self.limited_user("view_job")
        self.assertEqual(self.client.get(reverse("pricebook_item", args=[self.item.pk])).status_code, 403)


@override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test")
class FollowUpTests(DashboardBase):
    """r91: sent estimates with no answer, and the reminder email."""
    def setUp(self):
        super().setUp()
        from .models import Estimate, EstimateLine
        self.Estimate, self.EstimateLine = Estimate, EstimateLine
        self.j = self.job("estimate", name="Pat Hayes", address="12 Oak St")
        self.j.primary_contact.email = "pat@example.com"
        self.j.primary_contact.save()
        self.e = self.make(self.j, 1, 8)
        self.url = reverse("follow_ups")

    def make(self, job, version, days_ago, tier="single", status="sent"):
        e = self.Estimate.objects.create(job=job, version=version, tier=tier, status=status, sent_at=timezone.now() - timedelta(days=days_ago))
        self.EstimateLine.objects.create(estimate=e, description="Roof", quantity=1, unit_price_cents=900000)
        return e

    def remind(self, est=None, **kw):
        return self.client.post(self.url, {"estimate": (est or self.e).pk, **kw}, follow=True)

    def test_old_sent_estimate_is_due_and_recent_one_is_not(self):
        other = self.job("estimate", name="Dana Lee", address="9 Oak St")
        self.make(other, 1, 2)
        rows = fu.due(5)
        self.assertEqual([r["customer"] for r in rows], ["Pat Hayes"])
        self.assertEqual(len(fu.due(1)), 2)

    def test_answered_drafts_and_lost_jobs_are_left_out(self):
        for status in ("accepted", "declined", "draft"):
            j = self.job("estimate", name=status.title() + " Person", address="1 A St")
            self.make(j, 1, 20, status=status)
        lost = self.job("lost", name="Lost Person", address="2 B St")
        self.make(lost, 1, 20)
        self.assertEqual([r["customer"] for r in fu.due(5)], ["Pat Hayes"])

    def test_a_version_with_options_is_one_row_and_one_answer_removes_it(self):
        j = self.job("estimate", name="Opt Person", address="3 C St")
        self.make(j, 1, 9, "good")
        best = self.make(j, 1, 9, "best")
        self.assertEqual(len([r for r in fu.due(5) if r["customer"] == "Opt Person"]), 1)
        best.status = "accepted"
        best.save()
        self.assertEqual([r for r in fu.due(5) if r["customer"] == "Opt Person"], [])

    def test_page_lists_and_filters_by_days(self):
        self.assertContains(self.client.get(self.url), "Pat Hayes")
        self.assertContains(self.client.get(self.url + "?days=14"), "fu-none")
        self.assertContains(self.client.get(self.url + "?days=banana"), "Pat Hayes")      # falls back to the default

    def test_reminder_emails_with_link_records_note_and_resets_the_clock(self):
        r = self.remind()
        self.assertContains(r, "Reminder emailed to Pat Hayes")
        self.assertEqual(len(_mail.outbox), 1)
        m = _mail.outbox[0]
        self.assertEqual(m.to, ["pat@example.com"])
        self.assertIn("/e/", m.body)
        self.assertIn("12 Oak St", m.body)
        self.assertEqual(self.j.communications.filter(body__startswith=fu.PREFIX).count(), 1)
        self.assertEqual(fu.due(5), [])                       # just reminded, so quiet again
        row = fu.due(0)[0]
        self.assertEqual(row["reminders"], 1)

    def test_second_reminder_right_away_is_refused(self):
        self.remind()
        self.assertContains(self.remind(), "already sent")
        self.assertEqual(len(_mail.outbox), 1)

    def test_no_email_on_file_or_no_mail_setup(self):
        self.j.primary_contact.email = ""
        self.j.primary_contact.save()
        self.assertContains(self.remind(), "no email address")
        self.assertEqual(len(_mail.outbox), 0)
        self.assertContains(self.client.get(self.url), "No email on file")
        with override_settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}}):
            self.assertContains(self.client.get(self.url), "not set up")

    def test_failed_send_changes_nothing(self):
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("down")):
            self.assertContains(self.remind(), "could not be sent")
        self.assertEqual(self.j.communications.count(), 0)

    def test_view_only_login_sees_list_but_cannot_send(self):
        self.limited_user("view_estimate")
        html = self.client.get(self.url).content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertNotIn("Email a reminder", html)
        self.assertEqual(self.remind().redirect_chain, [])
        self.assertEqual(len(_mail.outbox), 0)

    def test_login_without_estimate_permission_is_refused(self):
        self.limited_user("view_job")
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_estimates_dashboard_links_to_the_page(self):
        html = self.client.get(reverse("admin:core_estimate_changelist")).content.decode()
        self.assertIn('id="es-follow"', html)
        self.assertIn(self.url, html)


class MyWorkTests(DashboardBase):
    """r92: the My work page shows a sales rep or project manager only their own jobs."""
    def setUp(self):
        super().setUp()
        from .models import Employee, Estimate, EstimateLine
        self.Employee, self.Estimate, self.EstimateLine = Employee, Estimate, EstimateLine
        self.rep = self.person("rep", "Riley Rep", "sales")
        self.pm = self.person("pm", "Pat Manager", "pm")
        self.mine_sales = self.job("estimate", name="Sam Sold", address="1 Rep St", sales_rep=self.rep)
        self.mine_pm = self.job("scheduled", name="Pam Managed", address="2 PM St", project_manager=self.pm, contract_total_cents=800000)
        self.other = self.job("estimate", name="Olly Other", address="3 Other St")
        self.url = reverse("my_work")

    def person(self, username, name, role):
        u = get_user_model().objects.create_user(username, password="pw", is_staff=True)
        emp = self.Employee.objects.create(name=name, role=role, user=u)
        roles.sync_user(u, role)
        return emp

    def as_(self, username):
        self.client.force_login(get_user_model().objects.get(username=username))
        return self.client.get(self.url)

    def test_rep_sees_only_their_own_jobs(self):
        html = self.as_("rep").content.decode()
        self.assertIn("Sam Sold", html)
        self.assertNotIn("Pam Managed", html)
        self.assertNotIn("Olly Other", html)

    def test_pm_sees_their_jobs_and_next_visit_and_visits_this_week(self):
        ScheduleEntry.objects.create(job=self.mine_pm, kind="install", starts_at=timezone.now() + timedelta(days=2), ends_at=timezone.now() + timedelta(days=2, hours=8))
        ScheduleEntry.objects.create(job=self.other, kind="install", starts_at=timezone.now() + timedelta(days=2), ends_at=timezone.now() + timedelta(days=2, hours=8))
        html = self.as_("pm").content.decode()
        self.assertIn("Pam Managed", html)
        self.assertIn("Next visit", html)
        self.assertIn("Visits in the next 7 days", html)
        self.assertEqual(html.count("Install"), 1)       # only their own visit

    def test_finished_and_lost_jobs_are_not_listed_as_open(self):
        self.job("lost", name="Lost Lou", address="4 L St", sales_rep=self.rep)
        self.job("paid", name="Paid Pia", address="5 P St", sales_rep=self.rep)
        html = self.as_("rep").content.decode()
        self.assertNotIn("Lost Lou", html)
        self.assertNotIn("Paid Pia", html)

    def test_waiting_estimates_and_sold_this_month(self):
        e = self.Estimate.objects.create(job=self.mine_sales, version=1, status="sent", sent_at=timezone.now() - timedelta(days=6))
        self.EstimateLine.objects.create(estimate=e, description="Roof", quantity=1, unit_price_cents=700000)
        won_job = self.job("contracted", name="Wendy Won", address="6 W St", sales_rep=self.rep)
        w = self.Estimate.objects.create(job=won_job, version=1, status="accepted", accepted_at=timezone.now(), accepted_total_cents=1200000)
        self.EstimateLine.objects.create(estimate=w, description="Roof", quantity=1, unit_price_cents=1200000)
        d = mw.build(self.rep, estimates_on=True)
        self.assertEqual([r["customer"] for r in d["waiting"]], ["Sam Sold"])
        self.assertEqual((d["won"]["n"], d["won"]["value"]), (1, "$12,000.00"))
        self.assertIn("Estimates waiting on an answer", self.as_("rep").content.decode())

    def test_unpaid_invoices_on_my_jobs_only(self):
        mine = Invoice.objects.create(job=self.mine_pm, kind="final", status="sent")
        InvoiceLine.objects.create(invoice=mine, description="Roof", quantity=1, unit_price_cents=500000)
        theirs = Invoice.objects.create(job=self.other, kind="final", status="sent")
        InvoiceLine.objects.create(invoice=theirs, description="Roof", quantity=1, unit_price_cents=900000)
        d = mw.build(self.pm, money=True)
        self.assertEqual([r["customer"] for r in d["unpaid"]["rows"]], ["Pam Managed"])
        self.assertEqual(d["unpaid"]["total"], "$5,000.00")

    def test_sections_the_login_may_not_see_are_left_out(self):
        u = get_user_model().objects.create_user("narrow", password="pw", is_staff=True)
        self.Employee.objects.create(name="Narrow", role="pm", user=u)
        u.groups.clear()                 # linking an employee gives the role's group; take it away to test a narrow login
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=["view_job"]))
        self.client.force_login(u)
        html = self.client.get(self.url).content.decode()
        for gone in ("mw-visits", "mw-waiting", "mw-unpaid"):
            self.assertNotIn(f'id="{gone}"', html)
        self.assertIn('id="mw-jobs"', html)

    def test_crew_lead_goes_to_my_day_and_unlinked_login_sees_a_note(self):
        lead = self.person("lead", "Lee Lead", "crew_lead")
        self.client.force_login(lead.user)
        self.assertRedirects(self.client.get(self.url), reverse("myday"), fetch_redirect_response=False)
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(self.url), "not linked to an employee")

    def test_sidebar_link_only_for_linked_people_who_see_jobs(self):
        self.assertIn(self.url, self.as_("rep").content.decode())
        self.client.force_login(self.boss)
        self.assertNotIn(f'href="{self.url}"', self.client.get(reverse("dashboard")).content.decode())


class EstimateDashboardTests(DashboardBase):
    def setUp(self):
        super().setUp()
        from .models import Estimate, EstimateLine
        self.Estimate, self.Line = Estimate, EstimateLine
        self.url = reverse("admin:core_estimate_changelist")

    def est(self, job, version=1, tier="single", status="draft", cents=100000, accepted_at=None):
        e = self.Estimate.objects.create(job=job, version=version, tier=tier, status=status, accepted_at=accepted_at)
        self.Line.objects.create(estimate=e, description="x", quantity=1, unit_price_cents=cents)
        return e

    def test_numbers(self):
        from . import estimate_stats
        now = timezone.now()
        a, b, c, d = (self.job("scheduled", name=n) for n in ("A", "B", "C", "D"))
        self.est(a, status="sent", cents=300000)
        self.est(a, tier="good", status="sent", cents=200000)         # same proposal, an alternative: counts once at the biggest
        self.est(b, status="accepted", cents=500000, accepted_at=now)
        self.est(c, status="declined", cents=100000)
        self.est(d, status="draft", cents=40000)
        s = estimate_stats.build(now)
        self.assertEqual((s["out"]["n"], s["out"]["value"]), (1, "$3,000"))
        self.assertEqual((s["won_month"]["n"], s["won_month"]["value"]), (1, "$5,000"))
        self.assertEqual((s["draft"]["n"], s["draft"]["value"]), (1, "$400"))
        self.assertEqual(s["win_rate"], 50)
        self.assertEqual(s["avg_won"], "$5,000")

    def test_list_shows_cards_that_link_to_filters(self):
        self.est(self.job("scheduled", name="A"), status="sent", cents=250000)
        html = self.client.get(self.url).content.decode()
        for want in ('id="est-dash"', 'id="es-out"', "?status__exact=sent", "$2,500"):
            self.assertIn(want, html)
        self.assertIn("Saved views", html)

    def test_empty_list_has_no_cards(self):
        self.assertNotIn('id="est-dash"', self.client.get(self.url).content.decode())


class EstimateTrendTests(EstimateDashboardTests):
    def test_trend_months_and_csv(self):
        from . import estimate_stats
        now = timezone.now()
        a, b = self.job("scheduled", name="A"), self.job("scheduled", name="B")
        self.est(a, status="accepted", cents=500000, accepted_at=now)
        self.est(b, status="accepted", cents=200000, accepted_at=now - timedelta(days=65))
        months = estimate_stats.build(now)["months"]
        self.assertEqual(len(months), 12)
        self.assertEqual((months[-1]["won_n"], months[-1]["won_dollars"]), (1, "$5,000"))
        self.assertEqual(sum(m["won_n"] for m in months), 2)
        html = self.client.get(self.url).content.decode()
        self.assertIn('id="es-trend"', html)
        r = self.client.get(self.url + "?trend_csv=1")
        self.assertEqual(r["Content-Type"], "text/csv")
        body = r.content.decode()
        self.assertTrue(body.startswith("Month,Proposals sent"))
        self.assertIn("5000.00", body)


class DemoEstimatesTests(DashboardBase):
    def test_demo_estimates_fill_the_dashboard_and_run_once(self):
        from django.core.management import call_command
        from . import demo_seed, estimate_stats
        from .models import Estimate
        for n in range(12):
            self.job("paid", name=f"Cust {n}", contract_total_cents=1000000 + n * 50000)
        made = demo_seed.add_estimates()
        self.assertGreater(made, 12)
        s = estimate_stats.build()
        self.assertGreater(s["out"]["n"], 0)
        self.assertGreater(s["draft"]["n"], 0)
        self.assertIsNotNone(s["win_rate"])
        self.assertTrue(s["reps"])
        self.assertEqual(demo_seed.add_estimates(), 0)
        self.assertEqual(Estimate.objects.count(), made)
        with self.settings(DEMO_MODE=False):
            from django.core.management.base import CommandError
            with self.assertRaises(CommandError):
                call_command("demo_add_estimates")


class EstimateMonthClickTests(EstimateDashboardTests):
    def test_bar_links_list_that_months_accepted_estimates(self):
        now = timezone.now()
        a, b = self.job("scheduled", name="Mia Thistle"), self.job("scheduled", name="Old Customer")
        self.est(a, status="accepted", cents=500000, accepted_at=now)
        self.est(b, status="accepted", cents=200000, accepted_at=now - timedelta(days=75))
        key = timezone.localtime(now).strftime("%Y-%m")
        html = self.client.get(self.url).content.decode()
        self.assertIn(f'href="?won_month={key}"', html)
        r = self.client.get(self.url + f"?won_month={key}")
        self.assertContains(r, "Mia Thistle")
        self.assertNotContains(r, "Old Customer")
        self.assertEqual(r.status_code, 200)

    def test_bad_month_value_is_ignored(self):
        self.est(self.job("scheduled", name="Mia Thistle"), status="accepted", accepted_at=timezone.now())
        r = self.client.get(self.url + "?won_month=nonsense")
        self.assertEqual(r.status_code, 200)


class SignInProtectionTests(TestCase):
    def setUp(self):
        self.u = get_user_model().objects.create_user("sam", password="right-pass-123", is_staff=True)
        self.login = reverse("admin:login")

    def bad(self, name="sam", n=1, ip="1.2.3.4"):
        for _ in range(n):
            r = self.client.post(self.login, {"username": name, "password": "nope", "next": "/admin/"}, REMOTE_ADDR=ip)
        return r

    def good(self, name="sam", ip="1.2.3.4"):
        return self.client.post(self.login, {"username": name, "password": "right-pass-123", "next": "/admin/"}, REMOTE_ADDR=ip)

    def test_four_wrong_then_right_works_and_clears_the_count(self):
        from .models import FailedSignIn
        self.bad(n=4)
        self.assertEqual(FailedSignIn.objects.filter(username="sam").count(), 4)
        self.assertEqual(self.good().status_code, 302)
        self.assertEqual(FailedSignIn.objects.filter(username="sam").count(), 0)

    def test_five_wrong_locks_even_the_right_password(self):
        self.bad(n=5)
        r = self.good()
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Sign-in is paused")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_lock_ends_after_the_window(self):
        from datetime import timedelta
        from .models import FailedSignIn
        self.bad(n=5)
        FailedSignIn.objects.update(at=timezone.now() - timedelta(minutes=16))
        self.assertEqual(self.good().status_code, 302)

    def test_username_case_and_wrong_usernames_count(self):
        self.bad(name="SAM", n=3)
        self.bad(name="sam", n=2)
        self.assertContains(self.good(), "Sign-in is paused")
        r = self.bad(name="nobody", n=5)
        self.assertContains(self.good(name="nobody"), "Sign-in is paused")    # same message whether or not the user exists

    def test_one_address_hammering_many_usernames_is_paused(self):
        for i in range(30):
            self.bad(name=f"guess{i}", ip="9.9.9.9")
        self.assertContains(self.good(ip="9.9.9.9"), "Sign-in is paused")
        self.assertEqual(self.good(ip="5.5.5.5").status_code, 302)           # other places are unaffected

    def test_other_users_are_not_locked(self):
        get_user_model().objects.create_user("kim", password="right-pass-123", is_staff=True)
        self.bad(n=5)
        self.assertEqual(self.good(name="kim", ip="7.7.7.7").status_code, 302)

    def test_failed_signins_page_is_for_owners_only(self):
        url = reverse("admin:core_failedsignin_changelist")
        self.client.force_login(self.u)
        self.assertEqual(self.client.get(url).status_code, 403)
        boss = get_user_model().objects.create_superuser("boss", password="x-pass-12345")
        self.client.force_login(boss)
        self.bad(n=2)                                    # (a successful sign-in clears that name's count, so record these last)
        self.assertContains(self.client.get(url), "sam")


class TwoStepTests(TestCase):
    def setUp(self):
        from . import two_step
        self.ts = two_step
        self.u = get_user_model().objects.create_user("sam", password="right-pass-123", is_staff=True)
        self.login = reverse("admin:login")
        self.page = reverse("two_step")

    def enable(self):
        self.client.force_login(self.u)
        self.client.post(self.page, {"action": "start"})
        secret = self.u.two_step.secret
        r = self.client.post(self.page, {"action": "confirm", "code": self.ts.code_at(secret)})
        self.client.logout()
        return secret, r

    def sign_in(self, code="", password="right-pass-123", ip="1.1.1.1"):
        return self.client.post(self.login, {"username": "sam", "password": password, "code": code, "next": "/admin/"}, REMOTE_ADDR=ip)

    def test_rfc_6238_test_vector(self):
        import base64
        secret = base64.b32encode(b"12345678901234567890").decode()
        self.assertEqual(self.ts.code_at(secret, 59), "287082")              # RFC 6238 appendix B (the 6 digits of 94287082)
        self.assertEqual(self.ts.code_at(secret, 1111111109), "081804")

    def test_off_by_default_and_password_only_still_works(self):
        self.assertEqual(self.sign_in().status_code, 302)

    def test_setup_shows_qr_then_confirm_turns_on_and_shows_recovery_codes(self):
        self.client.force_login(self.u)
        r = self.client.post(self.page, {"action": "start"})
        self.assertContains(r, "<svg")
        self.assertContains(r, self.u.two_step.secret)
        self.assertFalse(self.u.two_step.enabled)
        r = self.client.post(self.page, {"action": "confirm", "code": "000000"})
        self.assertContains(r, "not right")
        self.assertFalse(self.ts.is_on(self.u))
        r = self.client.post(self.page, {"action": "confirm", "code": self.ts.code_at(self.u.two_step.secret)})
        self.assertContains(r, 'id="ts-codes"')
        self.assertTrue(self.ts.is_on(self.u))

    def test_sign_in_needs_the_code_once_on(self):
        secret, _ = self.enable()
        r = self.sign_in()
        self.assertContains(r, "6-digit code")
        self.assertNotIn("_auth_user_id", self.client.session)
        from .models import TwoStep
        TwoStep.objects.filter(user=self.u).update(last_step=0)
        self.assertEqual(self.sign_in(code=self.ts.code_at(secret)).status_code, 302)

    def test_wrong_code_refused_and_counts_toward_the_lock(self):
        self.enable()
        for _ in range(5):
            self.sign_in(code="111111")
        self.assertContains(self.sign_in(code="111111"), "Sign-in is paused")

    def test_a_code_works_only_once(self):
        secret, _ = self.enable()
        from .models import TwoStep
        TwoStep.objects.filter(user=self.u).update(last_step=0)
        code = self.ts.code_at(secret)
        self.assertEqual(self.sign_in(code=code).status_code, 302)
        self.client.logout()
        self.assertEqual(self.sign_in(code=code).status_code, 200)

    def test_wrong_password_still_refused_with_a_good_code(self):
        secret, _ = self.enable()
        from .models import TwoStep
        TwoStep.objects.filter(user=self.u).update(last_step=0)
        self.assertEqual(self.sign_in(code=self.ts.code_at(secret), password="bad").status_code, 200)

    def test_recovery_code_works_once(self):
        _, r = self.enable()
        import re
        codes = re.findall(r"\b[0-9a-f]{4}-[0-9a-f]{4}\b", r.content.decode())
        self.assertEqual(len(set(codes)), 8)
        self.assertEqual(self.sign_in(code=codes[0]).status_code, 302)
        self.client.logout()
        self.assertEqual(self.sign_in(code=codes[0]).status_code, 200)
        self.assertEqual(self.sign_in(code=codes[1]).status_code, 302)

    def test_turning_off_needs_the_password(self):
        self.enable()
        self.client.force_login(self.u)
        r = self.client.post(self.page, {"action": "off", "password": "wrong"})
        self.assertContains(r, "password is not right")
        self.assertTrue(self.ts.is_on(self.u))
        self.client.post(self.page, {"action": "off", "password": "right-pass-123"})
        self.assertFalse(self.ts.is_on(self.u))

    def test_owner_can_switch_someone_off(self):
        self.enable()
        boss = get_user_model().objects.create_superuser("boss", password="x-pass-12345")
        self.client.force_login(boss)
        r = self.client.post(reverse("admin:auth_user_changelist"), {"action": "reset_two_step", "_selected_action": [self.u.pk]}, follow=True)
        self.assertContains(r, "switched off")
        self.assertFalse(self.ts.is_on(self.u))


class ChangeHistoryTests(DashboardBase):
    def setUp(self):
        super().setUp()
        from .models import ChangeLog, Estimate, EstimateLine
        self.Log = ChangeLog
        self.j = self.job("scheduled", name="Pat Hayes", contract_total_cents=1000000)
        self.inv = self.invoice(self.j, 600000)
        self.Log.objects.all().delete()                   # the helpers above ran with nobody behind them, so nothing was logged anyway
        self.e = Estimate.objects.create(job=self.j, version=1)
        self.Estimate, self.Line = Estimate, EstimateLine

    def test_nobody_signed_in_means_nothing_logged(self):
        self.inv.status = "void"
        self.inv.save()
        self.assertEqual(self.Log.objects.count(), 0)

    def test_admin_edit_is_logged_with_who_and_readable_values(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:core_estimate_change", args=[self.e.pk]))
        prefix = [fs.formset.prefix for fs in r.context["inline_admin_formsets"]][0]
        post = {"job": self.j.pk, "version": 1, "tier": "single", "status": "sent", "tax_rate": "0", "notes": "", "_continue": "1",
                f"{prefix}-TOTAL_FORMS": 0, f"{prefix}-INITIAL_FORMS": 0, f"{prefix}-MIN_NUM_FORMS": 0, f"{prefix}-MAX_NUM_FORMS": 1000}
        self.client.post(reverse("admin:core_estimate_change", args=[self.e.pk]), post)
        row = self.Log.objects.get(model="estimate", action="changed")
        self.assertEqual(row.who, "boss")
        self.assertEqual(row.job_id, self.j.pk)
        self.assertEqual([(c["f"], c["o"], c["n"]) for c in row.changes], [("Status", "Draft", "Sent")])

    def test_money_shown_as_dollars_and_stale_fields_do_not_show_as_changes(self):
        from . import changelog
        class R:  # a signed-in request
            user = self.boss
        changelog.set_request(R)
        try:
            stale = type(self.j).objects.get(pk=self.j.pk)
            other = type(self.j).objects.get(pk=self.j.pk)
            other.heads_up = "Dog in yard"
            other.save()
            stale.contract_total_cents = 1250000
            stale.save(update_fields=["contract_total_cents"])         # stale.heads_up is out of date but was not saved
        finally:
            changelog.clear()
        rows = list(self.Log.objects.filter(model="job", action="changed").order_by("id"))
        self.assertEqual([(c["f"], c["o"], c["n"]) for c in rows[1].changes], [("Contract total", "$10,000.00", "$12,500.00")])

    def test_create_and_delete_are_logged_and_payments_link_to_the_job(self):
        from . import changelog
        class R:
            user = self.boss
        changelog.set_request(R)
        try:
            from .models import Payment
            p = Payment.objects.create(invoice=self.inv, method="check", amount_cents=50000, received_at=timezone.localdate())
            p.delete()
        finally:
            changelog.clear()
        acts = list(self.Log.objects.filter(model="payment").values_list("action", "job_id"))
        self.assertEqual(acts, [("deleted", self.j.pk), ("created", self.j.pk)])        # newest first

    def test_customer_acceptance_is_logged_as_the_customer(self):
        from . import estimate_share
        self.Line.objects.create(estimate=self.e, description="x", quantity=1, unit_price_cents=500000)
        estimate_share.make_live(self.e)
        estimate_share.accept(self.e, self.e.pk, "Pat Hayes", True, ip="1.2.3.4")
        row = self.Log.objects.filter(model="estimate", action="changed").first()
        self.assertEqual(row.who, "Customer (online link)")
        self.assertTrue(any(c["f"] == "Status" and c["n"] == "Accepted" for c in row.changes))
        self.assertTrue(self.Log.objects.filter(model="job", who="Customer (online link)").exists())

    def test_activity_page_and_links_are_for_owners_only(self):
        from . import changelog
        class R:
            user = self.boss
        changelog.set_request(R)
        try:
            self.inv.status = "void"
            self.inv.save()
        finally:
            changelog.clear()
        url = reverse("admin:core_changelog_changelist")
        self.client.force_login(self.boss)
        html = self.client.get(url).content.decode()
        self.assertIn("boss", html)
        self.assertIn("Status", html)
        self.assertContains(self.client.get(url + f"?job={self.j.pk}"), "boss")
        self.assertContains(self.client.get(url + f"?object=invoice:{self.inv.pk}"), "boss")
        self.assertIn('id="jo-history"', self.client.get(reverse("job_overview", args=[self.j.pk])).content.decode())
        self.assertIn(changelog.history_url(self.inv), self.client.get(reverse("admin:core_invoice_change", args=[self.inv.pk])).content.decode().replace("&amp;", "&"))
        self.limited_user("view_job", "view_invoice", "change_invoice", "view_estimate")
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertNotIn('id="jo-history"', self.client.get(reverse("job_overview", args=[self.j.pk])).content.decode())
        self.assertNotIn("Who changed this invoice", self.client.get(reverse("admin:core_invoice_change", args=[self.inv.pk])).content.decode())


class ErrorAlertTests(TestCase):
    def setUp(self):
        from . import alerts
        self.alerts = alerts
        alerts._seen.clear()
        alerts._sent.clear()

    def boom(self):
        import logging
        try:
            raise ValueError("secret customer Pat Hayes 555-0100")
        except ValueError:
            import sys
            class Req:
                path, method = "/admin/job/5/", "POST"
                class user:
                    is_authenticated = True
                    @staticmethod
                    def get_username():
                        return "sam"
            rec = logging.LogRecord("django.request", logging.ERROR, __file__, 1, "Internal Server Error", None, sys.exc_info())
            rec.request = Req
            self.alerts.ErrorAlertHandler().emit(rec)

    def test_no_address_means_no_mail(self):
        from django.core import mail
        with self.settings(CRM_ALERT_EMAIL=""):
            self.boom()
        self.assertEqual(len(mail.outbox), 0)

    def test_report_has_page_user_and_traceback_but_no_data_and_is_throttled(self):
        from django.core import mail
        with self.settings(CRM_ALERT_EMAIL="a@x.com, b@x.com"):
            self.boom()
            self.boom()                                   # same error again: not mailed again
        self.assertEqual(len(mail.outbox), 1)
        m = mail.outbox[0]
        self.assertEqual(m.to, ["a@x.com", "b@x.com"])
        self.assertIn("ValueError", m.subject)
        self.assertIn("/admin/job/5/", m.body)
        self.assertIn("sam", m.body)
        self.assertIn("ValueError", m.body)

    def test_hourly_cap(self):
        from django.core import mail
        with self.settings(CRM_ALERT_EMAIL="a@x.com"):
            for i in range(25):
                self.alerts._allowed(("E", i))
            self.boom()
        self.assertEqual(len(mail.outbox), 0)

    def test_a_failing_mail_server_never_raises(self):
        from unittest import mock
        with self.settings(CRM_ALERT_EMAIL="a@x.com"), mock.patch.object(self.alerts, "send_alert", side_effect=OSError("down")):
            self.boom()                                   # must not raise

    def test_a_real_crash_in_a_page_is_reported(self):
        from django.core import mail
        from unittest import mock
        u = get_user_model().objects.create_superuser("boss2", password="x-pass-12345")
        self.client.force_login(u)
        self.client.raise_request_exception = False
        with self.settings(CRM_ALERT_EMAIL="a@x.com"), mock.patch("core.estimates.email_ready", side_effect=RuntimeError("kaboom")):
            r = self.client.get(reverse("error_alerts"))
        self.assertEqual(r.status_code, 500)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("RuntimeError", mail.outbox[0].subject)

    def test_page_shows_status_sends_test_and_is_owner_only(self):
        from django.core import mail
        u = get_user_model().objects.create_superuser("boss3", password="x-pass-12345")
        self.client.force_login(u)
        with self.settings(CRM_ALERT_EMAIL=""):
            r = self.client.get(reverse("error_alerts"))
            self.assertContains(r, "Not set up yet")
            r = self.client.post(reverse("error_alerts"))
            self.assertContains(r, "No alert address")
        with self.settings(CRM_ALERT_EMAIL="a@x.com"):
            r = self.client.post(reverse("error_alerts"))
            self.assertContains(r, "Test alert sent")
        self.assertEqual(len(mail.outbox), 1)
        reg = get_user_model().objects.create_user("reg", password="x-pass-12345", is_staff=True)
        self.client.force_login(reg)
        self.assertEqual(self.client.get(reverse("error_alerts")).status_code, 403)


class TestRestoreTests(TransactionTestCase):
    def setUp(self):
        self.base = _Path(_tempfile.mkdtemp())
        self.ov = override_settings(BACKUP_DIR=self.base / "b", BACKUP_EXTRA_DIR="", MEDIA_ROOT=self.base / "m")
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        _shutil.rmtree(self.base, ignore_errors=True)

    def test_portable_backup_passes_and_nothing_changes(self):
        u = get_user_model().objects.create_user("lee", password="pw")
        Employee.objects.create(name="Lee", role="dispatcher", user=u)
        Contact.objects.create(name="Pat Customer")
        r = bk.make_backup(portable=True)
        Contact.objects.create(name="Added after the backup")
        res = bk.test_restore(r.path)
        self.assertEqual(res["kind"], "portable")
        self.assertGreater(res["records"], 2)
        self.assertEqual(sorted(Contact.objects.values_list("name", flat=True)), ["Added after the backup", "Pat Customer"])    # untouched
        self.assertTrue(get_user_model().objects.filter(username="lee").exists())

    def test_file_backup_is_checked_for_readability(self):
        Contact.objects.create(name="Pat")
        r = bk.make_backup()
        if bk.is_sqlite():
            self.assertEqual(bk.test_restore(r.path)["kind"], "file")

    def test_damaged_backup_fails_cleanly(self):
        Contact.objects.create(name="Keep")
        r = bk.make_backup(portable=True)
        bad = r.path.with_name("crm-backup-20200101-000000.zip")
        with _zipfile.ZipFile(bad, "w") as z:
            z.writestr("data.json", "not json at all")
        with self.assertRaises(bk.BackupError):
            bk.test_restore(bad)
        self.assertEqual(Contact.objects.count(), 1)

    def test_button_is_owner_only_and_reports(self):
        r = bk.make_backup(portable=True)
        owner = get_user_model().objects.create_superuser("own", password="pw-12345-x")
        self.client.force_login(owner)
        resp = self.client.post(reverse("backup_test", args=[r.path.name]), follow=True)
        self.assertContains(resp, "Test passed")
        self.assertContains(self.client.get(reverse("backups")), "Test restore")
        lim = get_user_model().objects.create_user("lim", password="pw", is_staff=True)
        self.client.force_login(lim)
        self.assertEqual(self.client.post(reverse("backup_test", args=[r.path.name])).status_code, 403)
