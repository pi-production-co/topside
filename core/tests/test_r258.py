"""Tests: the review request goes out by itself a day or two after a job is finished (core/workflows.py, trigger job_done, action review)."""
# ruff: noqa
import os
from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.core import mail
from django.test import override_settings
from django.utils import timezone

from .. import sms, workflows
from ..models import BrandSettings, CallSettings, Contact, Job, ReviewRequest, TextMessage, Workflow, WorkflowRun
from .common import ReviewBase

TZ = ZoneInfo("America/Chicago")
WED_10 = datetime(2026, 10, 28, 10, 0, tzinfo=TZ)
ENV = {"TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_AUTH_TOKEN": "tok", "TWILIO_FROM": "+15015550100"}


@override_settings(PUBLIC_URL="https://app.example.test")
class Auto(ReviewBase):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.dict(os.environ, ENV), mock.patch.object(sms, "_post", return_value={"sid": "SM1"}), mock.patch("core.estimates.email_ready", return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        self.sent = sms._post
        Job.objects.filter(pk=self.job.pk).update(completed_at=date(2026, 10, 27))
        self.contact.refresh_from_db()

    def rule(self, **kw):
        d = dict(name="Ask for a review", enabled=True, enabled_on=WED_10 - timedelta(days=5), trigger="job_done", action="review", days=1)
        d.update(kw)
        return Workflow.objects.create(**d)

    def agree(self):
        s = CallSettings.current(); s.texting = True; s.save()
        Contact.objects.filter(pk=self.contact.pk).update(sms_consent_at=timezone.now())

    def test_emails_when_no_text_agreement(self):
        self.rule()
        out = workflows.run_all(WED_10)
        self.assertEqual(out["done"], 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("https://app.example.test/r/", mail.outbox[0].body)
        req = ReviewRequest.objects.get(job=self.job)
        self.assertEqual((req.status, req.channel), ("asked", "email"))
        self.assertEqual(WorkflowRun.objects.get().detail, "asked for a review by email")

    def test_texts_when_they_agreed(self):
        self.agree()
        self.rule()
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)
        self.assertEqual(ReviewRequest.objects.get(job=self.job).channel, "sms")
        self.assertEqual(len(mail.outbox), 0)
        self.assertTrue(self.sent.called)

    def test_only_once(self):
        self.rule()
        workflows.run_all(WED_10)
        self.assertEqual(workflows.run_all(WED_10)["done"], 0)
        self.assertEqual(len(mail.outbox), 1)

    def test_not_before_the_wait(self):
        self.rule(days=2)
        self.assertEqual(sum(workflows.run_all(WED_10).values()), 0)
        later = WED_10 + timedelta(days=1)
        self.assertEqual(workflows.run_all(later)["done"], 1)

    def test_no_backlog_from_before_the_rule_was_on(self):
        Job.objects.filter(pk=self.job.pk).update(completed_at=date(2026, 10, 20))
        self.rule(enabled_on=WED_10 - timedelta(hours=2))
        self.assertEqual(sum(workflows.run_all(WED_10).values()), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_already_asked_is_skipped(self):
        self.asked()
        self.rule()
        out = workflows.run_all(WED_10)
        self.assertEqual((out["done"], out["skipped"]), (0, 1))
        self.assertEqual(WorkflowRun.objects.get().detail, "already asked for a review")

    def test_chose_not_to_ask_is_skipped(self):
        self.act("skip")
        self.rule()
        self.assertEqual(workflows.run_all(WED_10)["skipped"], 1)
        self.assertEqual(len(mail.outbox), 0)

    def test_opted_out_falls_back_to_email_or_skips(self):
        self.agree()
        Contact.objects.filter(pk=self.contact.pk).update(sms_opt_out=True)
        self.rule()
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)
        self.assertEqual(ReviewRequest.objects.get(job=self.job).channel, "email")

    def test_nothing_to_send_to_is_skipped(self):
        Contact.objects.filter(pk=self.contact.pk).update(email="", phone="")
        self.rule()
        self.assertEqual(workflows.run_all(WED_10)["skipped"], 1)

    def test_no_review_link_is_skipped(self):
        BrandSettings.objects.filter(pk=1).update(review_url="")
        self.rule()
        out = workflows.run_all(WED_10)
        self.assertEqual(out["skipped"], 1)
        self.assertIn("review link", WorkflowRun.objects.get().detail)

    def test_waits_for_sending_hours(self):
        self.rule()
        for when in (WED_10.replace(hour=7), WED_10.replace(hour=19), datetime(2026, 11, 1, 10, 0, tzinfo=TZ)):
            self.assertEqual(sum(workflows.run_all(when).values()), 0)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)

    def test_lost_job_not_asked(self):
        from ..models import StageDefinition
        lost = StageDefinition.objects.create(key="lost", label="Lost", sort_order=9)
        Job.objects.filter(pk=self.job.pk).update(stage=lost)
        self.rule()
        self.assertEqual(sum(workflows.run_all(WED_10).values()), 0)

    def test_validation_and_words(self):
        base = dict(name="x", trigger="job_done", action="review", days=1, text="", snippet=None, employee=None, stage=None)
        workflows.validate(base)
        for bad in (dict(base, trigger="lead_new"), dict(base, trigger="invoice_overdue"), dict(base, action="email", snippet=1), dict(base, days=0), dict(base, action="assign", employee=1)):
            with self.assertRaises(ValueError):
                workflows.validate(bad)
        self.assertEqual(workflows.describe(self.rule()), "When a job was finished 1 day ago, ask the customer for a review (text if they agreed to texts, otherwise email).")
