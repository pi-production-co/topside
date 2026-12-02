"""Tests: an easier scheduling menu (r388). The sidebar's Scheduling group and the Schedule page's simpler toolbar."""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from .common import EstimateBase


def group(title):
    return next(g for g in settings.NAVIGATION_FULL if g["title"] == title)


class SidebarGroup(EstimateBase):
    def test_the_scheduling_links_in_order(self):
        self.assertEqual([i["title"] for i in group("Scheduling")["items"]],
                         ["Schedule hub", "Schedule", "Book a visit", "Visit list", "Crew days", "Crew day sheet", "Weather watch", "On call", "Reminder texts"])

    def test_crew_days_moved_from_home(self):
        self.assertNotIn("Crew days", [i["title"] for i in group("Home")["items"]])

    def test_book_a_visit_opens_the_visit_form_and_needs_the_add_permission(self):
        item = next(i for i in group("Scheduling")["items"] if i["title"] == "Book a visit")
        self.assertEqual(str(item["link"]), reverse("admin:core_scheduleentry_add"))
        self.assertEqual(item["permission"], "core.roles.can_add_visit")
        self.assertContains(self.client.get(reverse("dashboard")), "Book a visit")

    def test_someone_who_only_views_the_schedule_does_not_see_book_a_visit(self):
        u = get_user_model().objects.create_user("viewer", "v@x.com", "pw", is_staff=True)
        u.user_permissions.add(Permission.objects.get(codename="view_scheduleentry", content_type__app_label="core"))
        self.client.force_login(u)
        r = self.client.get(reverse("schedule_board"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Book a visit")
        self.assertNotContains(r, 'id="sb-add"')
        self.assertNotContains(r, "Click an empty day to book a visit there")


class ScheduleToolbar(EstimateBase):
    def test_add_visit_button_returns_to_the_board(self):
        r = self.client.get(reverse("schedule_board"))
        self.assertContains(r, 'id="sb-add"')
        self.assertContains(r, reverse("admin:core_scheduleentry_add") + "?from_board=1")

    def test_range_and_lanes_sit_in_one_options_menu(self):
        html = self.client.get(reverse("schedule_board") + "?days=14&mode=crews").content.decode()
        opts = html[html.index('id="sb-opts"'):]
        opts = opts[:opts.index("</details>")]
        for bit in ('aria-label="Range"', 'aria-label="Lanes"', "2 weeks &middot; Crews"):
            self.assertIn(bit, opts)
        self.assertEqual(html.count('aria-label="Range"'), 1)
        self.assertEqual(html.count('aria-label="Lanes"'), 1)

    def test_the_how_to_line_is_shown(self):
        r = self.client.get(reverse("schedule_board"))
        self.assertContains(r, 'id="sb-hint"')
        self.assertContains(r, "Drag a visit to move it")
