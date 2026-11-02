"""Tests: the customer-level "Do not ask for reviews" flag (r262)."""
# ruff: noqa
import os
from datetime import date, datetime
from unittest import mock
from zoneinfo import ZoneInfo

from django.core import mail
from django.test import override_settings
from django.urls import reverse

from .. import reviews as rev, sms, workflows
from ..models import Contact, ReviewRequest, Workflow, WorkflowRun
from .common import HcpBase, ReviewBase, cust, hjob

TZ = ZoneInfo("America/Chicago")
WED_10 = datetime(2026, 10, 28, 10, 0, tzinfo=TZ)


class Flag(ReviewBase):
    def flag(self):
        Contact.objects.filter(pk=self.contact.pk).update(no_review=True)

    def test_flagged_customer_is_not_in_the_ready_list(self):
        self.assertEqual(len(rev.plan(today=self.today)["ready"]), 1)
        self.flag()
        self.assertEqual(rev.plan(today=self.today)["ready"], [])

    def test_flagged_customer_cannot_be_asked_by_text_email_or_mark(self):
        self.flag()
        for fn in (lambda: rev.text(self.job.pk, self.boss, send=False), lambda: rev.email(self.job.pk, self.boss, send=False)):
            with self.assertRaises(rev.ReviewError) as cm:
                fn()
            self.assertIn("Do not ask for reviews", str(cm.exception))
        r = self.act("mark_text")
        self.assertFalse(ReviewRequest.objects.filter(job=self.job, status="asked").exists())

    @override_settings(PUBLIC_URL="https://app.example.test")
    def test_the_automation_skips_them(self):
        for p in (mock.patch.dict(os.environ, {"TWILIO_ACCOUNT_SID": "AC", "TWILIO_AUTH_TOKEN": "t", "TWILIO_FROM": "+15015550100"}), mock.patch.object(sms, "_post", return_value={"sid": "S"}), mock.patch("core.estimates.email_ready", return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        from ..models import Job
        Job.objects.filter(pk=self.job.pk).update(completed_at=date(2026, 10, 27))
        self.flag()
        Workflow.objects.create(name="r", enabled=True, enabled_on=WED_10 - __import__("datetime").timedelta(days=5), trigger="job_done", action="review", days=1)
        out = workflows.run_all(WED_10)
        self.assertEqual((out["done"], out["skipped"]), (0, 1))
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn("Do not ask for reviews", WorkflowRun.objects.get().detail)

    def test_unticking_lets_them_back_in(self):
        self.flag()
        Contact.objects.filter(pk=self.contact.pk).update(no_review=False)
        self.assertEqual(len(rev.plan(today=self.today)["ready"]), 1)

    def test_the_box_is_on_the_customer_page(self):
        r = self.client.get(reverse("admin:core_contact_change", args=[self.contact.pk]))
        self.assertContains(r, "Do not ask for reviews")


class Import(HcpBase):
    def test_no_review_tag_flags_the_customer_even_without_a_recent_job(self):
        self.run_import([cust("100", "Pat", "Hayes", Tags="'No Review'"), cust("101", "Sam", "Roe")], [hjob(1, "Pat Hayes")])
        self.assertTrue(Contact.objects.get(hcp_id="100").no_review)
        self.assertFalse(Contact.objects.get(hcp_id="101").no_review)
