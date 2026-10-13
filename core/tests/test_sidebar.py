"""Tests: the left-side menu groups (r112)."""
# ruff: noqa
from django.conf import settings
from django.urls import reverse

from .common import EstimateBase

GROUPS = ["Home", "Jobs & schedule", "Customers", "Sales & money", "Crews & labor", "Materials", "Setup", "Imports & cleanup"]


def nav():
    return settings.UNFOLD["SIDEBAR"]["navigation"]


class MenuLayoutTests(EstimateBase):
    def test_group_order(self):
        self.assertEqual([g["title"] for g in nav()], GROUPS)

    def test_only_the_first_group_has_no_separator(self):
        self.assertEqual([g["separator"] for g in nav()], [False] + [True] * 7)

    def test_no_link_is_listed_twice(self):
        titles = [i["title"] for g in nav() for i in g["items"]]
        self.assertEqual(len(titles), len(set(titles)))
        self.assertEqual(len(titles), 50)

    def test_every_link_has_a_destination_and_gated_ones_keep_their_permission(self):
        gated = {"Review requests": "core.roles.sees_reviews", "Reminder texts": "core.roles.sees_reminders", "Sort employees and subs": "core.roles.sees_people_sort",
                 "Import from QuickBooks": "core.roles.sees_hcp_import", "Backups": "core.backup.can_manage", "Branding": "core.branding.can_edit",
                 "Activity": "core.roles.sees_user", "Invoices": "core.roles.sees_invoice", "Job profit": "core.roles.sees_profit"}
        seen = {}
        for g in nav():
            for i in g["items"]:
                self.assertTrue(i["link"], i["title"])
                seen[i["title"]] = i.get("permission")
        for title, perm in gated.items():
            self.assertEqual(seen[title], perm, title)

    def test_items_moved_to_where_they_fit(self):
        where = {i["title"]: g["title"] for g in nav() for i in g["items"]}
        self.assertEqual(where["Review requests"], "Customers")
        self.assertEqual(where["Reminder texts"], "Customers")
        self.assertEqual(where["Sort employees and subs"], "Crews & labor")
        self.assertEqual(where["Job numbers"], "Imports & cleanup")
        self.assertEqual(where["Failed sign-ins"], "Setup")
        self.assertEqual(where["Pipeline"], "Jobs & schedule")

    def test_menu_renders_for_the_owner_with_the_new_group_names(self):
        r = self.client.get(reverse("dashboard"))
        for name in ("Jobs &amp; schedule", "Imports &amp; cleanup", "Customers"):
            self.assertContains(r, name)
