"""Tests: Sales hub (core/sales_hub_views.py)."""
from django.urls import reverse

from .. import texting
from ..models import Prospect, TextMessage
from .common import DashboardBase


class SalesHub(DashboardBase):
    def test_boss_sees_every_section(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("sales_hub"))
        self.assertEqual(r.status_code, 200)
        for t in ("Leads and calling", "Texting and email", "Automation", "Reports", "Call queue", "Automations", "Predicted vs actual"):
            self.assertContains(r, t)

    def test_counts_show(self):
        TextMessage.objects.create(direction="in", phone="+15015550199", body="hi", seen=False)
        self.client.force_login(self.boss)
        r = self.client.get(reverse("sales_hub"))
        self.assertContains(r, '<span class="n">1</span>', html=False)

    def test_limited_user_sees_only_what_they_may(self):
        self.client.force_login(self.limited_user("view_prospect"))
        r = self.client.get(reverse("sales_hub"))
        self.assertContains(r, "Call queue")
        self.assertNotContains(r, "Automations")
        self.assertNotContains(r, "Sales report")

    def test_no_access_is_403(self):
        self.client.force_login(self.limited_user("view_task"))
        self.assertEqual(self.client.get(reverse("sales_hub")).status_code, 403)

    def test_links_all_resolve(self):
        from .. import sales_hub_views as v
        for c in v.CARDS:
            self.assertTrue(v._url(c[3]))
