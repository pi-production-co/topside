"""Tests: draft-estimate reminders and automatic deposit links (core/workflows.py), plus the no-request link fix."""
# ruff: noqa
import os
from datetime import datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.core import mail
from django.test import override_settings
from django.utils import timezone

from .. import sms, workflows
from ..models import CallSettings, Contact, Estimate, EstimateLine, Invoice, Task, TextMessage, Workflow, WorkflowRun
from .common import DashboardBase

TZ = ZoneInfo("America/Chicago")
WED_10 = datetime(2026, 10, 28, 10, 0, tzinfo=TZ)
ENV = {"TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_AUTH_TOKEN": "tok", "TWILIO_FROM": "+15015550100"}


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.dict(os.environ, ENV), mock.patch.object(sms, "_post", return_value={"sid": "SM1"}), mock.patch("core.estimates.email_ready", return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        self.sent = sms._post
        self.job_ = self.job("estimate", "Doe roof", "1 Main St")
        c = self.job_.primary_contact
        Contact.objects.filter(pk=c.pk).update(phone="(501) 555-0101", email="doe@example.com")
        self.contact = Contact.objects.get(pk=c.pk)

    def estimate(self, status="draft", total=500000, **kw):
        e = Estimate.objects.create(job=self.job_, status=status, **kw)
        EstimateLine.objects.create(estimate=e, description="Roof", quantity=1, unit_price_cents=total)
        return e

    def rule(self, **kw):
        d = dict(name="R", enabled=True, enabled_on=WED_10 - timedelta(days=10), trigger="estimate_accepted", action="deposit", days=3, deposit_percent=50)
        d.update(kw)
        return Workflow.objects.create(**d)


class Draft(Base):
    def test_old_draft_makes_a_task_for_the_estimator_once(self):
        e = self.estimate()
        Estimate.objects.filter(pk=e.pk).update(created_at=WED_10 - timedelta(days=4))
        from ..models import Employee
        emp = Employee.objects.create(name="Ann", active=True)
        self.rule(trigger="estimate_draft", action="task", text="Finish the estimate for {name}", employee=emp, enabled_on=WED_10 - timedelta(days=10))
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)
        self.assertIn("Finish the estimate", Task.objects.get().title)
        self.assertEqual(workflows.run_all(WED_10)["done"], 0)

    def test_fresh_draft_sent_or_moot_drafts_are_left_alone(self):
        e = self.estimate()
        self.rule(trigger="estimate_draft", action="task", text="x", employee=None)
        self.assertEqual(sum(workflows.run_all(WED_10).values()), 0)               # not old enough
        Estimate.objects.filter(pk=e.pk).update(created_at=WED_10 - timedelta(days=5))
        self.estimate(status="sent", version=2)                                                # another version already went out
        self.assertEqual(sum(workflows.run_all(WED_10).values()), 0)

    def test_only_internal_actions_are_allowed(self):
        base = dict(name="x", trigger="estimate_draft", action="text", days=3, text="hi", snippet=None, employee=None, stage=None, deposit_percent=50)
        with self.assertRaises(ValueError):
            workflows.validate(base)
        workflows.validate(dict(base, action="notify"))


@override_settings(PUBLIC_URL="https://app.example.test")
class Deposit(Base):
    def accept(self, **kw):
        e = self.estimate(status="accepted", accepted_at=WED_10 - timedelta(hours=2), accepted_total_cents=500000, **kw)
        return e

    def test_creates_the_deposit_and_emails_the_link_when_no_text_agreement(self):
        self.accept()
        self.rule()
        out = workflows.run_all(WED_10)
        self.assertEqual(out["done"], 1)
        inv = Invoice.objects.get()
        self.assertEqual((inv.kind, inv.status, inv.total_cents), ("deposit", "sent", 250000))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("https://app.example.test/", mail.outbox[0].body)

    def test_texts_when_they_agreed(self):
        s = CallSettings.current(); s.texting = True; s.save()
        Contact.objects.filter(pk=self.contact.pk).update(sms_consent_at=timezone.now())
        self.accept()
        self.rule()
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)
        self.assertTrue(self.sent.called)
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn("https://app.example.test/", str(self.sent.call_args))

    def test_flagged_customers_are_skipped(self):
        Contact.objects.filter(pk=self.contact.pk).update(no_deposit_link=True)
        self.accept()
        self.rule()
        out = workflows.run_all(WED_10)
        self.assertEqual((out["done"], out["skipped"]), (0, 1))
        self.assertEqual(Invoice.objects.count(), 0)
        self.assertIn("Do not send deposit links", WorkflowRun.objects.get().detail)

    def test_uses_a_deposit_invoice_that_staff_already_drafted_and_skips_one_already_sent(self):
        self.accept()
        inv = Invoice.objects.create(job=self.job_, kind="deposit", status="draft")
        from ..models import InvoiceLine
        InvoiceLine.objects.create(invoice=inv, description="Deposit (30%)", quantity=1, unit_price_cents=150000)
        self.rule()
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)
        self.assertEqual(Invoice.objects.count(), 1)
        self.assertEqual(Invoice.objects.get().total_cents, 150000)
        WorkflowRun.objects.all().delete()
        self.assertEqual(workflows.run_all(WED_10)["skipped"], 1)                  # now it is Sent: do not send twice

    def test_small_jobs_and_jobs_with_other_invoices_are_skipped(self):
        self.accept()
        Estimate.objects.update(accepted_total_cents=80000)
        self.rule()
        self.assertEqual(workflows.run_all(WED_10)["skipped"], 1)
        WorkflowRun.objects.all().delete()
        Estimate.objects.update(accepted_total_cents=500000)
        Invoice.objects.create(job=self.job_, kind="final", status="draft")
        self.assertEqual(workflows.run_all(WED_10)["skipped"], 1)

    def test_before_the_rule_was_on_and_outside_sending_hours(self):
        self.accept()
        self.rule(enabled_on=WED_10 - timedelta(hours=1))                           # accepted two hours ago, before it was switched on
        self.assertEqual(sum(workflows.run_all(WED_10).values()), 0)
        Workflow.objects.update(enabled_on=WED_10 - timedelta(days=10))
        self.assertEqual(sum(workflows.run_all(WED_10.replace(hour=20)).values()), 0)
        self.assertEqual(Invoice.objects.count(), 0)
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)

    def test_without_a_website_address_nothing_is_sent(self):
        self.accept()
        self.rule()
        with override_settings(PUBLIC_URL=""):
            self.assertEqual(sum(workflows.run_all(WED_10).values()), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_validation(self):
        base = dict(name="x", trigger="estimate_accepted", action="deposit", days=3, text="", snippet=None, employee=None, stage=None, deposit_percent=50)
        workflows.validate(base)
        for bad in (dict(base, deposit_percent=0), dict(base, deposit_percent=101), dict(base, trigger="job_done"), dict(base, action="email", snippet=1)):
            with self.assertRaises(ValueError):
                workflows.validate(bad)
        self.assertIn("deposit invoice link", workflows.describe(self.rule()))
