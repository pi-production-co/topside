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
        # Arming the visit panel's destructive "cancel" confirm announces through the toast
        self.assertContains(r, "Click the button again to cancel this visit.")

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

    def test_people_get_a_column_even_when_empty_and_columns_carry_their_lane(self):
        r = self.client.get(self.url())
        self.assertContains(r, 'data-qs="employees=')
        self.assertContains(r, "sd-addmenu")

    def test_form_opens_at_the_clicked_time(self):
        r = self.client.get(reverse("admin:core_scheduleentry_add") + "?day=2026-10-19&at=13:30&kind=estimate")
        self.assertContains(r, 'value="13:30:00"')
        self.assertContains(r, 'value="14:30:00"')

    def test_late_click_does_not_run_past_midnight(self):
        r = self.client.get(reverse("admin:core_scheduleentry_add") + "?day=2026-10-19&at=15:00")
        self.assertContains(r, 'value="15:00:00"')
        self.assertContains(r, 'value="23:00:00"')
        r = self.client.get(reverse("admin:core_scheduleentry_add") + "?day=2026-10-19&at=20:00")
        self.assertContains(r, 'value="23:59:00"')

    def test_who_to_show_filter_limits_the_columns_and_is_remembered_in_links(self):
        a = self.visit(MONDAY, kind="estimate"); a.employees.set([self.rep])
        r = self.client.get(self.url())
        self.assertContains(r, "Show: everyone")
        r = self.client.get(self.url() + "&lane=emp:%d" % self.rep.pk)
        self.assertContains(r, "Show: 1 of")
        self.assertContains(r, "Show everyone")
        self.assertContains(r, "lane=emp%%3A%d" % self.rep.pk)          # prev/next keep the choice
        self.assertNotContains(r, "Lee Lead</div>")

    def test_week_view_link_keeps_the_choice(self):
        r = self.client.get(self.url() + "&lane=emp:%d" % self.rep.pk)
        self.assertContains(r, "start=")
        self.assertContains(r, "lane=emp%%3A%d" % self.rep.pk)
