"""Tests: text and call-reminder steps in the new-lead follow-up (core/lead_sequence.py)."""
import os
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.urls import reverse
from django.utils import timezone

from .. import lead_sequence as ls, lead_timeline, sms
from ..models import BrandSettings, CallSettings, Contact, LeadAlertSettings, LeadSequenceStep, Prospect, SequenceSend, TextMessage
from .common import DashboardBase
from .test_r219 import WEEKDAY_10AM

ENV = {"TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_AUTH_TOKEN": "tok", "TWILIO_FROM": "+15015550100"}


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.dict(os.environ, ENV), mock.patch("core.estimates.email_ready", return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        self.post = mock.patch.object(sms, "_post", return_value={"sid": "SM1"})
        self.post_mock = self.post.start()
        self.addCleanup(self.post.stop)
        b = BrandSettings.objects.first() or BrandSettings.objects.create()
        b.company_name, b.company_address, b.company_phone = "Acme Roofing", "1 Main St", "(501) 555-0100"
        b.save()
        s = CallSettings.current(); s.texting = True; s.save()
        self.seq = ls.current()
        self.seq.steps.all().delete()
        self.seq.enabled, self.seq.enabled_on = True, WEEKDAY_10AM.date() - timedelta(days=30)
        self.seq.save()
        LeadSequenceStep.objects.create(sequence=self.seq, days_after=0, kind="text", body="Hi {first_name}, it's {company}. Want a free roof look?")
        LeadSequenceStep.objects.create(sequence=self.seq, days_after=2, kind="call", body="Ask about hail date")
        LeadSequenceStep.objects.create(sequence=self.seq, days_after=5, kind="email", subject="Still there?", body="Hi {first_name}")

    def lead(self, email="sam@example.com", phone="(501) 555-0101", agreed=True, days_old=0, **kw):
        p = Prospect.objects.create(name="Sam Rivera", email=email, phone=phone, **kw)
        Prospect.objects.filter(pk=p.pk).update(created_at=WEEKDAY_10AM - timedelta(days=days_old))
        if agreed:
            Contact.objects.create(name="Sam Rivera", phone=phone, sms_consent_at=timezone.now())
        p.refresh_from_db()
        return p

    def go(self, at=WEEKDAY_10AM):
        return ls.run_auto(at)


class TextStep(Base):
    def test_text_goes_with_stop_line(self):
        p = self.lead()
        out = self.go()
        self.assertEqual((out["sent"], out["texts"]), (1, 1))
        sent = self.post_mock.call_args[0][1]
        self.assertEqual(sent["To"], "+15015550101")
        self.assertIn("Hi Sam, it's Acme Roofing", sent["Body"])
        self.assertTrue(sent["Body"].endswith("Reply STOP to opt out."))
        self.assertEqual(TextMessage.objects.get().prospect_id, p.pk)
        p.refresh_from_db()
        self.assertFalse(p.sequence_stopped)
        self.assertIn("automatic text 1 sent", p.notes)

    def test_second_text_has_no_stop_line(self):
        from .. import texting
        p = self.lead()
        texting.send_auto(p.phone, "one")
        texting.send_auto(p.phone, "two")
        self.assertFalse(TextMessage.objects.order_by("-id").first().body.endswith("opt out."))

    def test_no_agreement_skips_to_next_step(self):
        p = self.lead(agreed=False)
        self.assertEqual(self.go()["sent"], 0)
        self.assertEqual(self.post_mock.call_count, 0)
        sk = SequenceSend.objects.get()
        self.assertEqual((sk.kind, sk.result), ("text", "skipped"))
        later = WEEKDAY_10AM + timedelta(days=2, hours=1)       # the call step is now due
        self.assertEqual(ls.run_auto(later)["calls"], 1)

    def test_texted_us_counts_as_agreement(self):
        p = self.lead(agreed=False)
        TextMessage.objects.create(direction="in", phone="+15015550101", body="hi", created_at=WEEKDAY_10AM - timedelta(days=3))
        self.assertEqual(self.go()["texts"], 1)

    def test_opted_out_skipped(self):
        self.lead(sms_opt_out=True)
        self.go()
        self.assertEqual(self.post_mock.call_count, 0)

    def test_texting_off_waits(self):
        s = CallSettings.current(); s.texting = False; s.save()
        self.lead()
        out = self.go()
        self.assertEqual(out["sent"], 0)
        self.assertEqual(SequenceSend.objects.count(), 0)
        self.assertIn("Texting", out["note"])

    def test_reply_stops_everything(self):
        from .. import texting
        p = self.lead()
        self.go()
        texting.ingest("+15015550101", "yes please")
        later = WEEKDAY_10AM + timedelta(days=3)
        self.assertEqual(ls.run_auto(later)["sent"], 0)

    def test_twilio_failure_counts_failed_and_retries(self):
        self.lead()
        self.post_mock.side_effect = sms.SmsError("down")
        out = self.go()
        self.assertEqual((out["sent"], out["failed"]), (0, 1))
        self.assertFalse(SequenceSend.objects.exists())


class CallStep(Base):
    def test_call_reminder_queues_lead_and_notes(self):
        p = self.lead(days_old=3)
        self.go()                                                # text first
        later = WEEKDAY_10AM + timedelta(days=1, hours=1)
        out = ls.run_auto(later)
        self.assertEqual(out["calls"], 1)
        p.refresh_from_db()
        self.assertEqual(p.follow_up_on, timezone.localdate(later))
        self.assertIn("time to call them", p.notes)
        self.assertIn("Ask about hail date", p.notes)
        self.assertFalse(p.sequence_stopped)

    def test_call_reminder_alerts_team(self):
        s = LeadAlertSettings.current(); s.enabled = True; s.by_text = False; s.by_email = True; s.save()
        e = self.boss.employee if hasattr(self.boss, "employee") else None
        from ..models import Employee
        emp = Employee.objects.create(name="Rep One", email="rep@acme.test", active=True)
        p = self.lead(days_old=3, assigned_to=emp)
        self.go()
        ls.run_auto(WEEKDAY_10AM + timedelta(days=1, hours=1))
        self.assertTrue(any("Time to call Sam Rivera" in m.subject for m in mail.outbox))

    def test_no_phone_skips(self):
        p = self.lead(phone="", agreed=False, days_old=3)
        self.go()
        self.assertEqual(SequenceSend.objects.filter(result="skipped").count(), 1)

    def test_timeline_shows_reminder_not_duplicate_text(self):
        p = self.lead(days_old=3)
        self.go()
        ls.run_auto(WEEKDAY_10AM + timedelta(days=1, hours=1))
        titles = [e["title"] for e in lead_timeline.build(p)]
        self.assertTrue(any(t.startswith("Reminder to call them") for t in titles))
        self.assertEqual(sum(1 for t in titles if t == "Texted them"), 1)


class EmailStillWorks(Base):
    def test_email_step_after_others(self):
        p = self.lead(days_old=10)
        t = WEEKDAY_10AM
        self.go(t)
        t += timedelta(days=1, hours=1); ls.run_auto(t)
        t += timedelta(days=1, hours=1); out = ls.run_auto(t)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, "Still there?")

    def test_no_email_skips_email_step(self):
        self.lead(email="", days_old=10)
        t = WEEKDAY_10AM
        for _ in range(3):
            ls.run_auto(t)
            t += timedelta(days=1, hours=1)
        self.assertEqual(len(mail.outbox), 0)
        self.assertTrue(SequenceSend.objects.filter(kind="email", result="skipped").exists())


class SetupPage(Base):
    def test_save_mixed_steps(self):
        self.client.force_login(self.boss)
        r = self.client.post(reverse("lead_sequence"), {"enabled": "on", "days": ["0", "2", "6"], "kind": ["text", "call", "email"],
                                                       "subject": ["", "", "Hello"], "body": ["Hi {first_name}", "Call them", "Body"]}, follow=True)
        self.assertContains(r, "Saved.")
        self.assertEqual(list(self.seq.steps.values_list("kind", flat=True)), ["text", "call", "email"])

    def test_text_too_long_and_blank_rejected(self):
        self.client.force_login(self.boss)
        r = self.client.post(reverse("lead_sequence"), {"days": ["0"], "kind": ["text"], "subject": [""], "body": ["x" * 400]}, follow=True)
        self.assertContains(r, "up to 320")
        r = self.client.post(reverse("lead_sequence"), {"days": ["0"], "kind": ["call"], "subject": [""], "body": [""]}, follow=True)
        self.assertContains(r, "needs some text")

    def test_page_shows_kinds_and_status(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("lead_sequence"))
        self.assertContains(r, "a reminder to call")
        self.assertContains(r, "Texting is switched on")
