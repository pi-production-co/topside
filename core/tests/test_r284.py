"""Tests: sidebar opens one section at a time; the schedule board toolbar is grouped."""
# ruff: noqa
from datetime import date

from django.urls import reverse

from .common import PipelineTestBase


class SidebarAccordionTests(PipelineTestBase):
    def test_only_the_current_section_starts_open(self):
        self.client.force_login(self.boss)
        html = self.client.get("/app/").content.decode()
        opens = html.count("navigationOpen: true")
        self.assertEqual(opens, 1)
        self.assertIn("topside-menu-open", html)

    def test_sections_tell_each_other_to_fold(self):
        self.client.force_login(self.boss)
        html = self.client.get("/app/").content.decode()
        self.assertIn("x-on:topside-menu-open.window", html)
        self.assertIn("close(e)", html)


class ScheduleToolbarTests(PipelineTestBase):
    def test_toolbar_is_grouped(self):
        self.client.force_login(self.boss)
        page = self.client.get(reverse("schedule_board")).content.decode()
        self.assertIn('id="sb-jump"', page)
        self.assertIn('aria-label="View"', page)
        for label in ("Lanes", "Columns", "Week by hour"):          # r399 names
            self.assertIn(f">{label}</a>", page)
        self.assertIn(reverse("schedule_day"), page)
        self.assertIn(reverse("schedule_week_hours"), page)
        self.assertIn('aria-label="Jump to date"', page)
