"""Tests: hub pages for Jobs, Schedule, Marketing, Money, People and Setup (core/hubs.py)."""
# ruff: noqa
import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .. import hubs

SLUGS = list(hubs.HUBS)


class HubTests(TestCase):
    def setUp(self):
        self.boss = get_user_model().objects.create_superuser("hubboss", "b@x.com", "pw")
        self.client.force_login(self.boss)

    def test_every_card_matches_a_sidebar_entry(self):
        side = hubs._sidebar()
        for slug, (_t, _l, cards) in hubs.HUBS.items():
            for sec, title, text, key in cards:
                self.assertIn(title, side, f"{slug}: {title}")

    def test_no_card_listed_twice_in_a_hub(self):
        for slug, (_t, _l, cards) in hubs.HUBS.items():
            titles = [c[1] for c in cards]
            self.assertEqual(len(titles), len(set(titles)), slug)

    def test_every_hub_renders_with_counts(self):
        for slug in SLUGS:
            resp = self.client.get(reverse(f"{slug}_hub"))
            self.assertEqual(resp.status_code, 200, slug)
            self.assertContains(resp, hubs.HUBS[slug][0])

    def test_cards_link_to_the_sidebar_page(self):
        resp = self.client.get(reverse("jobs_hub"))
        self.assertContains(resp, reverse("pipeline_board"))
        self.assertContains(resp, reverse("stuck_jobs"))

    def test_accounting_cards_hidden_unless_the_suite_is_on(self):
        with mock.patch.dict(os.environ, {"CRM_ACCOUNTING": "off"}):
            resp = self.client.get(reverse("money_hub"))
            self.assertContains(resp, "Money summary")
            self.assertNotContains(resp, "Debits and credits by account")
            self.assertNotContains(resp, "Full accounting")
        with mock.patch.dict(os.environ, {"CRM_ACCOUNTING": "on"}):
            resp = self.client.get(reverse("money_hub"))
            self.assertContains(resp, "Debits and credits by account")

    def test_people_without_any_permission_get_403(self):
        nobody = get_user_model().objects.create_user("hubnone", "n@x.com", "pw", is_staff=True)
        self.client.force_login(nobody)
        for slug in SLUGS:
            self.assertEqual(self.client.get(reverse(f"{slug}_hub")).status_code, 403, slug)

    def test_a_hub_shows_only_what_the_person_may_see(self):
        from ..models import Employee
        from .. import roles
        u = get_user_model().objects.create_user("hubcrew", "c@x.com", "pw", is_staff=True)
        from django.contrib.auth.models import Permission
        u.user_permissions.add(Permission.objects.get(codename="view_crew", content_type__app_label="core"))
        self.client.force_login(u)
        resp = self.client.get(reverse("people_hub"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Crews")
        self.assertNotContains(resp, "Hours by person for each pay period")

    def test_hubs_are_in_the_sidebar_for_the_owner(self):
        resp = self.client.get(reverse("dashboard"))
        for title in ("Jobs hub", "Schedule hub", "Marketing hub", "Money hub", "People hub", "Setup hub"):
            self.assertContains(resp, title)

    def test_live_counts_are_worked_out(self):
        class R:  # a request stand-in; counts do not use it
            user = self.boss
        got = hubs._counts(R(), {"open_jobs", "stuck", "overdue", "unassigned", "deliveries", "approve", "corrections"})
        self.assertEqual(set(got), {"open_jobs", "stuck", "overdue", "unassigned", "deliveries", "approve", "corrections"})
