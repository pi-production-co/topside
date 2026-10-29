"""Tests: stalled leads, bulk email to leads, ringing the lead's owner (r248 features, shipped as r248)."""
import os
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.urls import reverse
from django.utils import timezone

from .. import calls, lead_stall
from ..models import BrandSettings, CallRecord, CallSettings, Employee, Job, LeadLog, Prospect, Snippet, TextMessage
from .common import DashboardBase


def old(p, days):
    Prospect.objects.filter(pk=p.pk).update(created_at=timezone.now() - timedelta(days=days))
    p.refresh_from_db()
    return p


class Stalled(DashboardBase):
    def test_quiet_lead_is_stalled(self):
        p = old(Prospect.objects.create(name="Quiet"), 12)
        self.assertEqual([x.pk for x in lead_stall.stalled()], [p.pk])
        self.assertGreaterEqual(lead_stall.stalled()[0].quiet_days, 11)

    def test_recent_lead_not(self):
        Prospect.objects.create(name="Fresh")
        self.assertEqual(lead_stall.stalled(), [])

    def test_planned_followup_not_stalled(self):
        old(Prospect.objects.create(name="Plan", follow_up_on=timezone.localdate() + timedelta(days=2)), 12)
        self.assertEqual(lead_stall.stalled(), [])

    def test_recent_activity_clears_it(self):
        p = old(Prospect.objects.create(name="Touched"), 12)
        LeadLog.objects.create(prospect=p, who="x", outcome="reached", at=timezone.now() - timedelta(days=2))
        self.assertEqual(lead_stall.stalled(), [])
        TextMessage.objects.create(direction="in", phone="+15015550101", prospect=p, created_at=timezone.now())
        self.assertEqual(lead_stall.stalled(), [])

    def test_closed_and_old_import_excluded(self):
        old(Prospect.objects.create(name="Lost", status="not_a_fit"), 12)
        old(Prospect.objects.create(name="Imported"), 400)
        self.assertEqual(lead_stall.stalled(), [])

    def test_attention_filter_and_banner(self):
        p = old(Prospect.objects.create(name="Quiet One"), 12)
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("prospect_timeline", args=[p.pk])), "Gone quiet")
        r = self.client.get(reverse("admin:core_prospect_changelist") + "?quiet=stalled")
        self.assertContains(r, "Quiet One")
        from .. import attention, dashboard as dash
        d = dash.build_dashboard("month", today=timezone.localdate())
        keys = {i["key"]: i for i in attention.build_attention(d, schedule=False, pipeline=True, money=False, time_clock=False)}
        self.assertIn("leads_stalled", keys)
        self.assertIn("quiet=stalled", keys["leads_stalled"]["url"])


class BulkEmail(DashboardBase):
    def setUp(self):
        super().setUp()
        p = mock.patch("core.estimates.email_ready", return_value=True)
        p.start(); self.addCleanup(p.stop)
        b = BrandSettings.objects.first() or BrandSettings.objects.create()
        b.company_name, b.company_address = "Acme", "1 Main"
        b.save()
        self.sn = Snippet.objects.filter(kind="email").first() or Snippet.objects.create(name="Hello", kind="email", subject="Hi {first_name}", body="Body for {first_name}")
        self.a = Prospect.objects.create(name="Ann Ames", email="ann@example.com")
        self.b = Prospect.objects.create(name="Bo Bell", email="bo@example.com", email_opt_out=True)
        self.c = Prospect.objects.create(name="Cy Cole")
        self.client.force_login(self.boss)

    def pick(self):
        self.client.post(reverse("admin:core_prospect_changelist"), {"action": "email_leads", "_selected_action": [self.a.pk, self.b.pk, self.c.pk]})

    def test_action_leads_to_page(self):
        r = self.client.post(reverse("admin:core_prospect_changelist"), {"action": "email_leads", "_selected_action": [self.a.pk, self.b.pk, self.c.pk]}, follow=True)
        self.assertContains(r, "Email these leads")
        self.assertContains(r, "<b>1</b> of 3")

    def test_send_skips_opted_out_and_no_email(self):
        self.pick()
        r = self.client.post(reverse("bulk_email"), {"snippet": self.sn.pk}, follow=True)
        self.assertContains(r, "Emailed 1 lead.")
        self.assertEqual([m.to for m in mail.outbox], [["ann@example.com"]])
        self.assertIn("Unsubscribe", mail.outbox[0].body)
        self.assertTrue(LeadLog.objects.filter(prospect=self.a, outcome="email").exists())

    def test_nothing_picked(self):
        r = self.client.get(reverse("bulk_email"), follow=True)
        self.assertContains(r, "Pick some leads")

    def test_needs_permission(self):
        self.client.force_login(self.limited_user("view_prospect"))
        self.assertEqual(self.client.get(reverse("bulk_email")).status_code, 403)


class RingOwner(DashboardBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_AUTH_TOKEN": "tok", "TWILIO_FROM": "+15015550100"})
        p.start(); self.addCleanup(p.stop)
        b = BrandSettings.objects.first() or BrandSettings.objects.create()
        b.company_phone = "(501) 555-0100"
        b.save()
        self.rep = Employee.objects.create(name="Rep", phone="(501) 555-0188", active=True)
        self.p = Prospect.objects.create(name="Pat", phone="(501) 555-0101", assigned_to=self.rep)

    def twiml(self):
        rec = calls.start_inbound("+15015550101", "CA1")
        return calls.incoming_twiml(rec, "https://app.example.com")

    def test_off_rings_office_only(self):
        x = self.twiml()
        self.assertIn("+15015550100", x)
        self.assertNotIn("+15015550188", x)

    def test_on_rings_both(self):
        s = CallSettings.current(); s.ring_owner = True; s.save()
        x = self.twiml()
        self.assertIn("+15015550100", x)
        self.assertIn("+15015550188", x)

    def test_unknown_caller_office_only(self):
        s = CallSettings.current(); s.ring_owner = True; s.save()
        rec = calls.start_inbound("+15015559999", "CA2")
        self.assertNotIn("+15015550188", calls.incoming_twiml(rec, "https://app.example.com"))

    def test_job_estimator_used(self):
        s = CallSettings.current(); s.ring_owner = True; s.save()
        self.p.assigned_to = None; self.p.save()
        from ..models import Contact
        c = Contact.objects.create(name="Pat C", phone="(501) 555-0101")
        j = self.job("lead", "Roof", "1 Main"); j.primary_contact = c; j.sales_rep = self.rep; j.save()
        self.assertIn("+15015550188", self.twiml())
