"""Tests: the tab strip on the My day family of pages (core/tabs.py). Off until CRM_MENU=slim; each tab only for people who may open it."""
from django.test import override_settings
from django.urls import reverse

from .. import tabs
from ..models import Employee
from .common import DashboardBase

FAMILY_URLS = ["myday", "tasks", "my_work", "mentions", "calendar_feed"]


class TabStripTests(DashboardBase):
    def setUp(self):
        super().setUp()
        Employee.objects.create(name="Boss Person", role="owner", user=self.boss)

    def test_nothing_changes_while_the_slim_menu_is_off(self):
        for name in FAMILY_URLS:
            r = self.client.get(reverse(name))
            self.assertEqual(r.status_code, 200, name)
            self.assertNotContains(r, 'id="tabs-my_day"', msg_prefix=name)

    @override_settings(MENU_SLIM=True)
    def test_every_page_in_the_family_shows_all_the_tabs_with_the_current_one_marked(self):
        for name in FAMILY_URLS:
            r = self.client.get(reverse(name))
            self.assertEqual(r.status_code, 200, name)
            self.assertContains(r, 'id="tabs-my_day"', msg_prefix=name)
            for other in FAMILY_URLS:
                self.assertContains(r, f'href="{reverse(other)}"', msg_prefix=f"{name} -> {other}")
            self.assertContains(r, f'<a href="{reverse(name)}" class="on" aria-current="page">', msg_prefix=name)
            self.assertEqual(r.content.decode().count('class="on" aria-current="page"'), 1, name)

    @override_settings(MENU_SLIM=True)
    def test_a_tab_is_left_out_for_someone_who_may_not_open_it(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_user("crewbie", password="pw", is_staff=True)
        Employee.objects.create(name="Crew Person", role="laborer", user=u)
        self.client.force_login(u)
        r = self.client.get(reverse("myday"))
        self.assertContains(r, 'id="tabs-my_day"')
        self.assertContains(r, f'href="{reverse("tasks")}"')
        self.assertNotContains(r, f'<a href="{reverse("my_work")}"')                    # a laborer has no jobs of their own to list

    @override_settings(MENU_SLIM=True)
    def test_a_single_tab_is_not_shown_on_its_own(self):
        from types import SimpleNamespace
        from unittest import mock
        request = SimpleNamespace(user=self.boss, resolver_match=None)
        only_today = {"my_day": [("Today", "myday", None)]}
        with mock.patch.dict(tabs.FAMILIES, only_today, clear=True):
            self.assertEqual(tabs.tabs_for("my_day", request), [])

    def test_unknown_family_is_empty(self):
        with override_settings(MENU_SLIM=True):
            self.assertEqual(tabs.tabs_for("nope", None), [])


JOBS_URLS = ["pipeline_board", "admin:core_job_changelist", "stuck_jobs", "gantt", "jobs_hub"]
SCHEDULE_URLS = ["schedule_board", "visit_list", "on_call", "weather_watch", "reminders", "crew_days", "schedule_hub"]


class JobsAndScheduleTabs(DashboardBase):
    def check_family(self, family, names, always_on=("day_sheet",)):
        for name in names:
            r = self.client.get(reverse(name))
            self.assertEqual(r.status_code, 200, name)
            self.assertContains(r, f'id="tabs-{family}"', msg_prefix=name)
            for other in list(names) + list(always_on):
                self.assertContains(r, f'href="{reverse(other)}"', msg_prefix=f"{name} -> {other}")
            self.assertContains(r, f'<a href="{reverse(name)}" class="on" aria-current="page">', msg_prefix=name)

    def test_off_by_default(self):
        for name in JOBS_URLS + SCHEDULE_URLS:
            r = self.client.get(reverse(name))
            self.assertNotContains(r, 'class="ts"', msg_prefix=name)

    @override_settings(MENU_SLIM=True)
    def test_jobs_pages_share_one_strip(self):
        self.check_family("jobs", JOBS_URLS, always_on=())

    @override_settings(MENU_SLIM=True)
    def test_schedule_pages_share_one_strip(self):
        self.check_family("schedule", SCHEDULE_URLS)

    @override_settings(MENU_SLIM=True)
    def test_the_printable_day_sheet_has_no_strip(self):
        r = self.client.get(reverse("day_sheet"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'class="ts"')

    @override_settings(MENU_SLIM=True)
    def test_other_hubs_have_no_strip_yet(self):
        r = self.client.get(reverse("marketing_hub"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'class="ts"')

    @override_settings(MENU_SLIM=True)
    def test_someone_who_only_sees_jobs_gets_only_job_tabs(self):
        self.limited_user("view_job", "view_scheduleentry")
        r = self.client.get(reverse("pipeline_board"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f'href="{reverse("stuck_jobs")}"')
        self.assertContains(r, 'id="tabs-jobs"')
        r = self.client.get(reverse("visit_list"))
        self.assertContains(r, f'href="{reverse("schedule_board")}"')
        self.assertNotContains(r, f'<a href="{reverse("reminders")}"')                 # reminder texts need their own permission
