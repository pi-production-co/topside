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
