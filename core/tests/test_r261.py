"""Tests: the on-call roster (core/oncall.py, core/oncall_views.py)."""
from datetime import date, timedelta

from django.urls import reverse

from .. import oncall
from ..models import Employee, OnCallWeek
from .common import DashboardBase

MON = date(2026, 11, 2)           # a Monday


class Roster(DashboardBase):
    def setUp(self):
        super().setUp()
        self.e = [Employee.objects.create(name=n, role="sales", active=True) for n in ("Eli", "Fay")]
        self.t = [Employee.objects.create(name=n, role="laborer", active=True) for n in ("Al", "Bo", "Cy", "Di", "Ed")]

    def test_week_runs_monday_to_sunday(self):
        oncall.save_week(MON, self.e[0], [self.t[0], self.t[1]])
        for i in range(7):
            self.assertEqual(oncall.for_date(MON + timedelta(days=i))["estimator"], self.e[0])
        self.assertIsNone(oncall.for_date(MON + timedelta(days=7)))
        self.assertIsNone(oncall.for_date(MON - timedelta(days=1)))

    def test_any_day_saves_to_that_weeks_monday(self):
        oncall.save_week(MON + timedelta(days=3), self.e[0], [])
        self.assertEqual(OnCallWeek.objects.get().week_start, MON)

    def test_blank_week_deletes_it(self):
        oncall.save_week(MON, self.e[0], [self.t[0]])
        oncall.save_week(MON, None, [])
        self.assertEqual(OnCallWeek.objects.count(), 0)

    def test_fill_in_turn_rotates_estimators_and_pairs_of_techs(self):
        n = oncall.fill_in_turn(MON, 4, self.e, self.t)
        self.assertEqual(n, 4)
        got = [(w.estimator.name, sorted(t.name for t in w.techs.all())) for w in OnCallWeek.objects.order_by("week_start")]
        self.assertEqual(got, [("Eli", ["Al", "Bo"]), ("Fay", ["Cy", "Di"]), ("Eli", ["Al", "Ed"]), ("Fay", ["Bo", "Cy"])])

    def test_fill_leaves_set_weeks_alone_unless_replace(self):
        oncall.save_week(MON, self.e[1], [self.t[4]])
        self.assertEqual(oncall.fill_in_turn(MON, 2, self.e, self.t), 1)
        self.assertEqual(OnCallWeek.objects.get(week_start=MON).estimator, self.e[1])
        self.assertEqual(oncall.fill_in_turn(MON, 2, self.e, self.t, replace=True), 2)
        self.assertEqual(OnCallWeek.objects.get(week_start=MON).estimator, self.e[0])

    def test_fill_needs_somebody(self):
        with self.assertRaises(ValueError):
            oncall.fill_in_turn(MON, 3, [], [])

    def test_for_days_gives_one_entry_per_week(self):
        oncall.fill_in_turn(MON, 2, self.e, self.t)
        got = oncall.for_days([MON + timedelta(days=i) for i in range(14)])
        self.assertEqual([w["week"] for w in got], [MON, MON + timedelta(days=7)])
        self.assertIn("Eli (estimator)", oncall.words(got[0]))


class Pages(Roster):
    def test_page_shows_weeks_and_saves_one(self):
        r = self.client.get(reverse("on_call"))
        self.assertContains(r, "On call")
        self.assertContains(r, "Fill many weeks in turn")
        r = self.client.post(reverse("on_call"), {"week": MON.isoformat(), "estimator": self.e[0].pk, "tech1": self.t[0].pk, "tech2": self.t[1].pk, "note": "Hail week"})
        self.assertEqual(r.status_code, 302)
        w = OnCallWeek.objects.get()
        self.assertEqual((w.estimator, w.note, w.techs.count()), (self.e[0], "Hail week", 2))

    def test_fill_from_the_page(self):
        r = self.client.post(reverse("on_call"), {"do": "fill", "start": MON.isoformat(), "weeks": "3", "est": [self.e[0].pk, self.e[1].pk], "tech": [t.pk for t in self.t[:4]]})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(OnCallWeek.objects.count(), 3)

    def test_a_limited_user_can_look_but_not_change(self):
        oncall.save_week(date.today() - timedelta(days=date.today().weekday()), self.e[0], [self.t[0]])
        u = self.limited_user("view_scheduleentry")
        self.client.force_login(u)
        self.assertContains(self.client.get(reverse("on_call")), "Eli")
        self.assertEqual(self.client.post(reverse("on_call"), {"week": MON.isoformat(), "estimator": self.e[1].pk}).status_code, 403)

    def test_someone_without_schedule_access_is_refused(self):
        self.client.force_login(self.limited_user("view_task"))
        self.assertEqual(self.client.get(reverse("on_call")).status_code, 403)

    def test_this_weeks_crew_shows_on_the_schedule_and_day_sheet(self):
        from django.utils import timezone
        today = timezone.localdate()
        oncall.save_week(today, self.e[0], [self.t[0], self.t[1]])
        self.assertContains(self.client.get(reverse("schedule_board")), "On call")
        self.assertContains(self.client.get(reverse("schedule_board")), "Eli (estimator)")
        self.assertContains(self.client.get(reverse("day_sheet") + f"?date={today}"), "Al and Bo")
