"""Tests: board."""
# ruff: noqa
from .common import (
    BoardTestBase,
    BrandSettings,
    Contact,
    Crew,
    DashboardBase,
    Employee,
    Job,
    JobFile,
    MONDAY,
    MyDayBase,
    Note,
    Permission,
    PipelineTestBase,
    Property,
    ScheduleEntry,
    Subcontractor,
    TimeEntry,
    at,
    brandmod,
    cm,
    date,
    get_user_model,
    jdays,
    json,
    moves,
    myday,
    reverse,
    sched,
    sfmod,
    timedelta,
    timezone,
)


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
        # Arming a destructive confirm (cancel a visit, remove a saved view) announces through the toast
        self.assertContains(response, "Click the button again to cancel this visit.")
        self.assertContains(response, "within 3 seconds to remove")      # the saved-filters "Remove?" confirm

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
        e = self.visit(MONDAY)
        undo = self.move(e, delta_days=1)["undo"]
        for after in (["x"], {"nope": {}}, "text"):
            with self.assertRaises(moves.MoveError):
                moves.restore({**undo, "after": after})

    # -- r366: undo never puts back a snapshot over someone else's later change ----------
    def test_undo_refuses_once_someone_else_moved_the_visit_again(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        mine = self.move(e, delta_days=3)["undo"]
        self.move(e, delta_days=1)                                   # a colleague moves it on to the Friday
        with self.assertRaisesMessage(moves.MoveError, "changed since"):
            moves.restore(mine)
        self.assertEqual(self.local(ScheduleEntry.objects.get(pk=e.pk).starts_at).date(), MONDAY + timedelta(days=4))

    def test_undo_refuses_after_a_reassignment_or_status_change_too(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        mine = self.move(e, delta_days=2)["undo"]
        moves.set_status(ScheduleEntry.objects.get(pk=e.pk), "confirmed")
        with self.assertRaises(moves.MoveError):
            moves.restore(mine)
        status_undo = moves.set_status(ScheduleEntry.objects.get(pk=e.pk), "in_progress")["undo"]
        ScheduleEntry.objects.get(pk=e.pk).employees.set([self.a])
        with self.assertRaises(moves.MoveError):
            moves.restore(status_undo)
        self.assertEqual(ScheduleEntry.objects.get(pk=e.pk).status, "in_progress")

    def test_undo_still_works_after_an_unrelated_edit(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        mine = self.move(e, delta_days=2)["undo"]
        ScheduleEntry.objects.filter(pk=e.pk).update(notes="Gate code 1234")      # nothing a move changes
        moves.restore(mine)
        self.assertEqual(self.local(ScheduleEntry.objects.get(pk=e.pk).starts_at).date(), MONDAY)

    def test_undoing_a_rain_reschedule_keeps_a_copy_someone_has_moved_since(self):
        e = self.visit(MONDAY, assigned_crew=self.crew, status="rained_out")
        r = self.move(e, delta_days=1)
        self.move(r["entry"], delta_days=1)                          # the new visit is moved again
        with self.assertRaises(moves.MoveError):
            moves.restore(r["undo"])
        self.assertTrue(ScheduleEntry.objects.filter(pk=r["entry"].pk).exists())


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

    def test_undoing_a_rain_out_changes_nothing_if_one_visit_was_changed_since(self):
        a = self.visit(MONDAY, assigned_crew=self.crew)
        b = self.visit(MONDAY, kind="tearoff")
        result = moves.rain_out(MONDAY)
        moves.set_status(ScheduleEntry.objects.get(pk=b.pk), "cancelled")     # the office cancels one of them afterwards
        with self.assertRaises(moves.MoveError):
            moves.restore(result["undo"])
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.status, b.status), ("rained_out", "cancelled"))        # all or nothing: the other one stays rained out too

    def test_undo_endpoint_says_why_it_refused(self):
        e = self.visit(MONDAY, assigned_crew=self.crew)
        data = self.client.post(reverse("schedule_move"), json.dumps({"entry": e.pk, "delta_days": 2}), content_type="application/json").json()
        moves.apply_move(ScheduleEntry.objects.get(pk=e.pk), delta_days=1)
        r = self.client.post(reverse("schedule_undo"), json.dumps(data["undo"]), content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("changed since", r.json()["error"])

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
        from .. import saved_filters as sfmod
        q = sfmod.clean_query("start=2026-10-05&days=7&mode=people&lane=emp:1&lane=emp:2")
        self.assertNotIn("start=", q)
        self.assertIn("lane=emp%3A1", q)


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
