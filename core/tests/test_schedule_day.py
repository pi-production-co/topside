"""Tests: the by-the-hour schedule page."""
# ruff: noqa
from .common import BoardTestBase, MONDAY, reverse, get_user_model


class ByTheHourTests(BoardTestBase):
    def setUp(self):
        super().setUp()
        u = get_user_model().objects.create_superuser("boss", "b@x.com", "pw")
        self.client.force_login(u)

    def url(self, day=MONDAY, **kw):
        q = "&".join(f"{k}={v}" for k, v in {"date": day.isoformat(), **kw}.items())
        return reverse("schedule_day") + "?" + q

    def test_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url()).status_code, 302)

    def test_shows_a_visit_at_its_hour(self):
        e = self.visit(MONDAY, start_h=9, end_h=11, kind="estimate")
        e.employees.set([self.rep])
        r = self.client.get(self.url())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Estimate appointment")
        self.assertContains(r, "Sam Sales")

    def test_empty_day_says_so(self):
        self.assertContains(self.client.get(self.url()), "Nothing scheduled this day")

    def test_multi_day_visit_appears_on_a_middle_day(self):
        self.visit(MONDAY, days=2, assigned_crew=self.crew)
        from datetime import timedelta
        self.assertContains(self.client.get(self.url(MONDAY + timedelta(days=1))), "Install")

    def test_bad_date_and_crews_mode_do_not_crash(self):
        self.assertEqual(self.client.get(reverse("schedule_day") + "?date=nope&mode=crews").status_code, 200)

    def test_late_visit_stretches_the_hours(self):
        self.visit(MONDAY, start_h=21, end_h=23, kind="estimate", assigned_crew=self.crew)
        self.assertContains(self.client.get(self.url()), "9 pm")
