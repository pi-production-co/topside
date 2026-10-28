from django.urls import reverse

from .common import DashboardBase


class TimingReportTests(DashboardBase):
    def test_owner_gets_report_others_get_page(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("dashboard") + "?timing=1")
        self.assertEqual(r.status_code, 200)
        self.assertIn("queries", r.content.decode())
        self.assertIn("Slowest code", r.content.decode())
        self.assertNotIn("Slowest code", self.client.get(reverse("dashboard")).content.decode())

    def test_non_owner_sees_normal_page(self):
        u = self.limited_user("view_job", "view_invoice", "view_payment")
        self.client.force_login(u)
        self.assertNotIn("Slowest code", self.client.get(reverse("dashboard") + "?timing=1").content.decode())
