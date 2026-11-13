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
