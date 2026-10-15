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


class QuickAddTests(BoardTestBase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@x.com", "pw"))

    def test_dashboard_has_a_new_estimate_button(self):
        from django.urls import reverse
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, "+ New estimate")
        self.assertContains(r, "kind=estimate")

    def test_estimate_form_opens_at_nine_for_an_hour_with_the_kind_chosen(self):
        from django.urls import reverse
        r = self.client.get(reverse("admin:core_scheduleentry_add") + "?kind=estimate&day=2026-10-19")
        self.assertContains(r, 'value="09:00:00"')
        self.assertContains(r, 'value="10:00:00"')
        self.assertContains(r, '<option value="estimate" selected>')

    def test_visit_form_still_opens_at_seven(self):
        from django.urls import reverse
        r = self.client.get(reverse("admin:core_scheduleentry_add") + "?day=2026-10-19")
        self.assertContains(r, 'value="07:00:00"')

    def test_board_cells_carry_the_add_link_the_menu_uses(self):
        from django.urls import reverse
        r = self.client.get(reverse("schedule_board"))
        self.assertContains(r, "sb-addmenu")
        self.assertContains(r, "Estimate appointment")
