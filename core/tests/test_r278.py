"""Tests: the dashboard opens on the last 30 days early in a month (core/dashboard.py default_range)."""
# ruff: noqa
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .. import dashboard as dash


class DefaultRangeTests(TestCase):
    def test_early_month_uses_last_30(self):
        for d in (1, 4, 5):
            self.assertEqual(dash.default_range(date(2026, 11, d)), "last30")

    def test_later_in_month_uses_this_month(self):
        for d in (6, 15, 30):
            self.assertEqual(dash.default_range(date(2026, 11, d)), "month")

    def test_picking_a_range_still_wins(self):
        u = get_user_model().objects.create_superuser("drboss", "b@x.com", "pw")
        self.client.force_login(u)
        resp = self.client.get(reverse("dashboard") + "?range=year")
        self.assertEqual(resp.context["d"].range_key, "year")
        resp = self.client.get(reverse("dashboard"))
        self.assertEqual(resp.context["d"].range_key, dash.default_range())
