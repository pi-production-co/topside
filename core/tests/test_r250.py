"""Tests: Automations, the "when this happens, do that" rules (core/workflows.py, core/automation_views.py)."""
import os
from datetime import datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.core import mail
from django.urls import reverse
from django.utils import timezone

from .. import sms, texting, workflows
from ..models import (BrandSettings, CallSettings, Contact, Employee, Estimate, Invoice, JobStageHistory, LeadEmail, Prospect, Snippet, Task, TextMessage, Workflow, WorkflowRun)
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
        b = BrandSettings.objects.first() or BrandSettings.objects.create()
        b.company_name, b.company_address, b.company_phone = "Acme", "1 Main", "(501) 555-0100"
        b.save()
        self.ann = Employee.objects.create(name="Ann", phone="(501) 555-0188", email="ann@acme.test", active=True)
        self.t0 = WED_10 - timedelta(days=30)

    def rule(self, **kw):
        d = dict(name="R", enabled=True, enabled_on=self.t0, trigger="lead_new", action="task", text="Call {name}", employee=self.ann, days=7)
        d.update(kw)
        return Workflow.objects.create(**d)

    def lead(self, days_old=0, **kw):
        p = Prospect.objects.create(name="Pat Lee", phone="(501) 555-0101", email="pat@example.com", **kw)
        Prospect.objects.filter(pk=p.pk).update(created_at=WED_10 - timedelta(days=days_old))
        p.refresh_from_db()
        return p


class Triggers(Base):
    def test_new_lead_makes_task_once(self):
        self.rule()
        self.lead()
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)
        t = Task.objects.get()
        self.assertEqual((t.title, t.assigned_to), ("Call Pat Lee", self.ann))
        self.assertEqual(workflows.run_all(WED_10)["done"], 0)
        self.assertEqual(Task.objects.count(), 1)

    def test_old_backlog_ignored(self):
        self.rule(enabled_on=WED_10)
        self.lead(days_old=5)
        self.assertEqual(workflows.run_all(WED_10)["done"], 0)

    def test_off_rule_does_nothing(self):
        self.rule(enabled=False)
        self.lead()
        self.assertEqual(workflows.run_all(WED_10)["done"], 0)

    def test_source_filter(self):
        self.rule(only_source="facebook")
        self.lead(source="Website")
        self.assertEqual(workflows.run_all(WED_10)["done"], 0)

    def test_quiet_lead(self):
        self.rule(trigger="lead_quiet", days=7, enabled_on=WED_10 - timedelta(days=20))
        self.lead(days_old=10)
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)

    def test_quiet_lead_already_quiet_before_rule_is_ignored(self):
        self.rule(trigger="lead_quiet", days=7, enabled_on=WED_10 - timedelta(days=2))
        self.lead(days_old=20)
        self.assertEqual(workflows.run_all(WED_10)["done"], 0)

    def test_reply_by_text_and_email(self):
        self.rule(trigger="lead_reply")
        p = self.lead(days_old=1)
        TextMessage.objects.create(direction="in", phone="+15015550101", body="yes please", prospect=p, created_at=WED_10 - timedelta(hours=2))
        q = Prospect.objects.create(name="Quinn", email="q@example.com")
        LeadEmail.objects.create(prospect=q, direction="in", subject="hi", body="hello", received_at=WED_10 - timedelta(hours=1))
        self.assertEqual(workflows.run_all(WED_10)["done"], 2)

    def test_stop_reply_is_not_a_reply(self):
        self.rule(trigger="lead_reply")
        p = self.lead(days_old=1)
        TextMessage.objects.create(direction="in", phone="+15015550101", body="STOP.", prospect=p, created_at=WED_10 - timedelta(hours=2))
        self.assertEqual(workflows.run_all(WED_10)["done"], 0)

    def test_estimate_waiting(self):
        self.rule(trigger="estimate_waiting", days=5, enabled_on=WED_10 - timedelta(days=9), text="Chase the estimate for {name}")
        j = self.job("estimate", "Sam Roe", "1 Main")
        Estimate.objects.create(job=j, status="sent", sent_at=WED_10 - timedelta(days=6))
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)
        self.assertEqual(Task.objects.get().job, j)
        self.assertIn("Sam Roe", Task.objects.get().title)

    def test_invoice_overdue(self):
        self.rule(trigger="invoice_overdue", days=10, enabled_on=WED_10 - timedelta(days=20), text="Call about the invoice")
        j = self.job("invoiced", "Doe roof", "2 Main")
        inv = self.invoice(j, 100000)
        Invoice.objects.filter(pk=inv.pk).update(status="sent", due_date=(WED_10 - timedelta(days=12)).date())
        out = workflows.run_all(WED_10)
        self.assertEqual(out["done"] + out["skipped"], 1)

    def test_job_stage(self):
        j = self.job("lead", "Stage job", "3 Main")
        self.rule(trigger="job_stage", stage=j.stage, text="Order materials for {name}", enabled_on=WED_10 - timedelta(days=1))
        JobStageHistory.objects.create(job=j, to_stage=j.stage)
        JobStageHistory.objects.filter(job=j).update(changed_at=WED_10 - timedelta(hours=3))
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)
        self.assertIn("Stage job", Task.objects.get().title)


class Actions(Base):
    def test_notify(self):
        self.rule(action="notify", text="New lead {name}")
        self.lead()
        out = workflows.run_all(WED_10)
        self.assertEqual(out["done"], 1)
        self.assertTrue(any("New lead Pat Lee" in m.body for m in mail.outbox))

    def test_text_needs_agreement(self):
        s = CallSettings.current(); s.texting = True; s.save()
        self.rule(action="text", text="Hi {first_name}, it's {company}.")
        self.lead()
        self.assertEqual(workflows.run_all(WED_10)["skipped"], 1)
        self.assertEqual(TextMessage.objects.count(), 0)

    def test_text_sent_when_agreed(self):
        s = CallSettings.current(); s.texting = True; s.save()
        Contact.objects.create(name="Pat Lee", phone="(501) 555-0101", sms_consent_at=timezone.now())
        self.rule(action="text", text="Hi {first_name}, it's {company}.")
        self.lead()
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)
        self.assertIn("Hi Pat, it's Acme.", TextMessage.objects.get().body)

    def test_customer_messages_wait_outside_hours(self):
        s = CallSettings.current(); s.texting = True; s.save()
        Contact.objects.create(name="Pat Lee", phone="(501) 555-0101", sms_consent_at=timezone.now())
        self.rule(action="text", text="Hi")
        self.lead()
        night = WED_10.replace(hour=22)
        self.assertEqual(workflows.run_all(night), {"done": 0, "skipped": 0, "failed": 0})
        self.assertEqual(WorkflowRun.objects.count(), 0)
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)

    def test_email_snippet(self):
        sn = Snippet.objects.create(name="Hello", kind="email", subject="Hi {first_name}", body="Thanks {first_name}")
        self.rule(action="email", snippet=sn)
        self.lead()
        self.assertEqual(workflows.run_all(WED_10)["done"], 1)
        self.assertEqual(mail.outbox[0].subject, "Hi Pat")
        self.assertIn("Unsubscribe", mail.outbox[0].body)

    def test_email_skips_opted_out(self):
        sn = Snippet.objects.create(name="Hello", kind="email", subject="s", body="b")
        self.rule(action="email", snippet=sn)
        self.lead(email_opt_out=True)
        self.assertEqual(workflows.run_all(WED_10)["skipped"], 1)
        self.assertEqual(mail.outbox, [])

    def test_follow_up_and_assign(self):
        self.rule(action="follow_up", follow_in_days=2)
        self.rule(name="A", action="assign", employee=self.ann)
        p = self.lead()
        workflows.run_all(WED_10)
        p.refresh_from_db()
        self.assertEqual(p.follow_up_on, timezone.localdate(WED_10) + timedelta(days=2))
        self.assertEqual(p.assigned_to, self.ann)

    def test_task_without_anyone_is_skipped(self):
        self.rule(employee=None)
        self.lead()
        self.assertEqual(workflows.run_all(WED_10)["skipped"], 1)

    def test_one_failure_does_not_stop_the_rest(self):
        self.rule()
        self.lead()
        with mock.patch.object(workflows, "perform", side_effect=[RuntimeError("boom"), "ok"]):
            Prospect.objects.create(name="Second")
            out = workflows.run_all(WED_10 + timedelta(minutes=1))
        self.assertEqual(out["failed"], 1)
        self.assertEqual(out["done"], 1)


class Validation(Base):
    def test_rules(self):
        base = dict(name="x", trigger="lead_new", action="task", text="t", days=7, stage=None, snippet=None, employee=None)
        workflows.validate(base)
        for bad in (dict(trigger="job_stage"), dict(trigger="estimate_waiting", action="email", snippet=1), dict(action="email", snippet=None), dict(action="assign"),
                    dict(text=""), dict(trigger="lead_quiet", days=0), dict(name=" "), dict(action="text", text="x" * 400)):
            with self.assertRaises(ValueError):
                workflows.validate({**base, **bad})

    def test_describe(self):
        wf = Workflow(name="x", trigger="lead_quiet", days=7, action="task", employee=self.ann, text="t")
        self.assertEqual(workflows.describe(wf), "When a lead has gone quiet for 7 days, add a task for Ann.")


class Pages(Base):
    def test_create_toggle_delete(self):
        self.client.force_login(self.boss)
        r = self.client.post(reverse("automation_new"), {"name": "Chase", "trigger": "lead_quiet", "days": "7", "action": "task", "text": "Call {name}", "employee": self.ann.pk}, follow=True)
        self.assertContains(r, "Saved.")
        wf = Workflow.objects.get()
        self.assertFalse(wf.enabled)
        r = self.client.post(reverse("automation_toggle", args=[wf.pk]), follow=True)
        wf.refresh_from_db()
        self.assertTrue(wf.enabled)
        self.assertIsNotNone(wf.enabled_on)
        self.assertContains(self.client.get(reverse("automations")), "gone quiet for 7 days")
        self.client.post(reverse("automation_delete", args=[wf.pk]))
        self.assertEqual(Workflow.objects.count(), 0)

    def test_bad_rule_shows_message(self):
        self.client.force_login(self.boss)
        r = self.client.post(reverse("automation_new"), {"name": "x", "trigger": "estimate_waiting", "days": "5", "action": "assign", "text": "", "employee": self.ann.pk})
        self.assertContains(r, "only works for leads")
        self.assertEqual(Workflow.objects.count(), 0)

    def test_permission(self):
        self.client.force_login(self.limited_user("view_prospect"))
        self.assertEqual(self.client.get(reverse("automations")).status_code, 403)
        self.assertEqual(self.client.post(reverse("automation_toggle", args=[1])).status_code, 403)
