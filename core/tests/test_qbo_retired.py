"""Tests: the QuickBooks Online connection is gone (r344), and the QuickBooks Desktop pieces that used it still work on their own."""
# ruff: noqa
import importlib
from io import StringIO
from types import SimpleNamespace

from django.apps import apps as django_apps
from django.conf import settings
from django.core.management import call_command
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from .. import qb_names, qbd, qbd_match, qbd_settings
from ..models import Contact, Invoice, QbdLink, QboConnection
from .common import DashboardBase


class Gone(DashboardBase):
    def test_the_old_addresses_no_longer_exist(self):
        for name in ("qbo_connection", "qbo_connect", "qbo_callback", "qbo_disconnect", "qbo_invoice_settings", "qbo_cost_settings", "qbo_pull_costs", "qbo_send_notes", "qbo_payments", "qbo_log",
                     "invoice_qbo", "note_quickbooks"):
            with self.assertRaises(NoReverseMatch, msg=name):
                reverse(name, args=[1]) if name in ("invoice_qbo", "note_quickbooks") else reverse(name)
        self.client.force_login(self.boss)
        for path in ("/app/quickbooks/", "/app/quickbooks/connect/", "/app/quickbooks/payments/", "/app/quickbooks/log/"):
            self.assertEqual(self.client.get(path).status_code, 404, path)
        self.assertEqual(self.client.post("/app/invoice/1/quickbooks/", {"action": "send"}).status_code, 404)
        self.assertEqual(self.client.post("/app/notes/1/quickbooks/").status_code, 404)

    def test_no_settings_are_left_for_the_online_keys(self):
        for key in ("QBO_CLIENT_ID", "QBO_CLIENT_SECRET", "QBO_ENVIRONMENT", "QBO_REDIRECT_URI"):
            self.assertFalse(hasattr(settings, key), key)

    def test_the_menu_and_the_setup_hub_do_not_offer_it(self):
        self.client.force_login(self.boss)
        self.assertNotContains(self.client.get(reverse("setup_hub")), "Connect to QuickBooks Online")
        titles = [i.get("title") for g in settings.NAVIGATION_FULL for i in g.get("items", [])]
        self.assertNotIn("QuickBooks connection", titles)
        self.assertIn("Import from QuickBooks", titles)                         # the report-file import stays

    def test_the_file_import_page_still_opens_without_a_pull_from_quickbooks_online(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("qbo_import"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Pull straight from QuickBooks")
        self.assertNotContains(r, "Connect Topside to QuickBooks")
        self.assertContains(r, "Import")

    def test_an_invoice_page_and_a_job_page_have_no_send_to_quickbooks_online_buttons(self):
        inv = Invoice.objects.create(job=self.job1 if hasattr(self, "job1") else self.job("scheduled"), kind="final", status="sent", sent_at=timezone.now())
        self.client.force_login(self.boss)
        r = self.client.get(reverse("invoice_print", args=[inv.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "invoice-qbo")
        self.assertNotContains(r, "Send to QuickBooks")
        j = self.client.get(reverse("job_overview", args=[inv.job_id]))
        self.assertNotContains(j, "send to QuickBooks")

    def test_the_hourly_job_runs_without_the_cost_pull(self):
        out = StringIO()
        call_command("send_reminders", stdout=out)
        self.assertNotIn("QuickBooks job costs", out.getvalue())

    def test_the_privacy_page_describes_what_topside_really_does(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("privacy"))
        self.assertContains(r, "QuickBooks Web Connector")
        self.assertNotContains(r, "QuickBooks' own payment page")
        self.assertNotContains(r, "(Intuit) account")


class DesktopKeepsWorking(DashboardBase):
    def test_the_naming_helpers_kept_their_rules(self):
        c = lambda name: SimpleNamespace(name=name)
        self.assertEqual(qb_names.customer_name(c("Pat and Sam Hayes")), "Hayes, Pat and Sam")
        self.assertEqual(qb_names.customer_name(c("Hayes, Pat")), "Hayes, Pat")                 # already has a comma
        self.assertEqual(qb_names.customer_name(c("Summit Roofing LLC")), "Summit Roofing LLC")  # a business word
        self.assertEqual(qb_names.customer_name(c("Unit 4 Pat Lee")), "Unit 4 Pat Lee")          # has a digit
        self.assertEqual(qb_names.customer_name(c("")), "Customer")
        self.assertEqual(qb_names.name_options(c("Pat Hayes")), ["Hayes, Pat", "Pat Hayes"])
        self.assertEqual(qb_names.name_options(c("Hayes, Pat")), ["Hayes, Pat"])

    def test_a_job_with_a_name_uses_it_and_one_without_uses_the_label_and_the_date(self):
        j = self.job("scheduled")
        j.name = "Re-roof 2026.10.02"
        self.assertEqual(qb_names.job_name(j, "Roofing"), "Re-roof 2026.10.02")
        j.name = ""
        self.assertRegex(qb_names.job_name(j, "Repair"), r"^Repair \d{4}\.\d{2}\.\d{2}$")
        self.assertRegex(qb_names.job_name(j, ""), r"^Roofing \d{4}\.\d{2}\.\d{2}$")

    def test_the_job_label_now_lives_on_the_desktop_link_and_is_used_by_matching(self):
        self.assertEqual(qbd.link().job_label, "Roofing")
        qbd_settings.save(self.boss, {"job_label": "  Re-roof   job "})
        self.assertEqual(qbd.link().job_label, "Re-roof job")
        self.assertEqual(qbd_match._job_label(), "Re-roof job")
        qbd_settings.save(self.boss, {"job_label": ""})
        self.assertEqual(qbd.link().job_label, "Roofing")                                    # blank falls back to the default

    def test_the_settings_page_shows_and_saves_the_label(self):
        from ..models import QbdRecord
        QbdRecord.objects.create(kind="item", list_id="L1-1", full_name="Services", name="Services", detail="Service")       # the page asks for QuickBooks' lists first
        self.client.force_login(self.boss)
        r = self.client.get(reverse("qbd_settings"))
        self.assertContains(r, 'name="job_label"')
        self.client.post(reverse("qbd_settings"), {"job_label": "Tear-off"}, follow=True)
        self.assertEqual(QbdLink.objects.get().job_label, "Tear-off")

    def test_the_old_value_is_carried_across_by_the_migration(self):
        mig = importlib.import_module("core.migrations.0162_qbd_job_label")
        qbd.link()
        QboConnection.objects.all().delete()
        QboConnection.objects.create(job_label="Tear-off")
        mig.copy_job_label(django_apps, None)
        self.assertEqual(QbdLink.objects.get().job_label, "Tear-off")
        QboConnection.objects.update(job_label="   ")
        QbdLink.objects.update(job_label="Kept")
        mig.copy_job_label(django_apps, None)
        self.assertEqual(QbdLink.objects.get().job_label, "Kept")                           # a blank old value never overwrites
