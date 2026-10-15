"""Tests: estimate appointments on the schedule."""
# ruff: noqa
from .common import BoardTestBase, MONDAY, ScheduleEntry, sched


class EstimateAppointmentTests(BoardTestBase):
    def test_kind_is_offered_with_a_plain_label(self):
        self.assertIn(("estimate", "Estimate appointment"), ScheduleEntry.Kind.choices)

    def test_estimate_with_an_estimator_shows_in_that_lane(self):
        e = self.visit(MONDAY, kind="estimate")
        e.employees.set([self.rep])
        board = sched.build_board(MONDAY)
        self.assertEqual(len(self.lane(board, "Sam Sales").bars), 1)

    def test_estimate_with_nobody_needs_assignment(self):
        self.visit(MONDAY, kind="estimate")
        board = sched.build_board(MONDAY)
        self.assertEqual(len(self.lane(board, "Needs assignment").bars), 1)

    def test_estimate_is_weather_sensitive(self):
        self.assertIn(ScheduleEntry.Kind.ESTIMATE, sched.WEATHER_KINDS)
