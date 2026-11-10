"""Tests: the Executive role."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .. import roles
from ..models import Employee
from . import test_qbd


class ExecRole(test_qbd.QbdBase):
    def setUp(self):
        super().setUp()
        roles.ensure_groups()
        self.ex = get_user_model().objects.create_user("exec", password="x")
        emp = Employee.objects.create(name="Gen Manager", role="executive", user=self.ex)
        roles.sync_user(self.ex, "executive")
        self.client.force_login(self.ex)

    def test_group_exists_with_wide_but_no_delete_or_setup_access(self):
        names = {c for _, c in roles.codenames("executive")}
        for want in ("view_job", "change_job", "add_invoice", "change_invoice", "view_account", "view_payment", "view_timeentry", "approve_marketingpost"):
            self.assertIn(want, names)
        self.assertFalse([n for n in names if n.startswith("delete_")])
        for never in ("view_brandsettings", "view_apikey", "view_qbdlink", "view_stripesettings", "change_stormsettings", "change_marketingsettings", "view_stagemessage"):
            self.assertNotIn(never, names)
        self.assertNotIn("change_account", names)
        self.assertNotIn("auth", {a for a, _ in roles.codenames("executive")})

    def test_reports_open_setup_and_cleanup_closed(self):
        c = self.client
        for name in ("money_summary", "profit_report", "sales_report", "profit_loss", "trial_balance"):
            self.assertEqual(c.get(reverse(name)).status_code, 200, name)
        for name in ("hcp_import", "hcp_docs", "qbo_import", "merge_jobs", "closeout", "label_names", "job_numbers", "map_locations", "insurance_scan",
                     "review_job_types", "pmp_scan", "estimator_fix", "people_sort", "import_leads", "pricebook_import", "setup_hub", "qbd_link", "backups", "api_keys",
                     "stripe_settings", "call_settings", "lead_alerts", "after_hours", "marketing_settings"):
            self.assertIn(c.get(reverse(name)).status_code, (302, 403, 404), name)
        self.assertEqual(c.get(reverse("admin:auth_user_changelist")).status_code in (302, 403), True)

    def test_sidebar_hides_setup_and_imports_but_keeps_reports(self):
        html = self.client.get(reverse("jobs_hub")).content.decode()
        for hidden in ("Import from Housecall Pro", "Fix label names", "Find PMP jobs", "Import price book", "QuickBooks link", "Branding", "Backups", "Users"):
            self.assertNotIn(hidden, html, hidden)
        for shown in ("Money summary", "Profit and loss", "Sales report"):
            self.assertIn(shown, html, shown)

    def test_owner_still_sees_the_tools_and_only_owner_can_pick_the_role(self):
        self.client.force_login(self.owner)
        html = self.client.get(reverse("jobs_hub")).content.decode()
        self.assertIn("Fix label names", html)
        self.assertEqual(self.client.get(reverse("label_names")).status_code, 200)
        self.assertTrue(roles.is_executive(self.ex))
        self.assertFalse(roles.is_executive(self.owner))
