"""Tests: round-robin lead routing, sending text snippets, voicemail transcript length (r246)."""
import os
from unittest import mock

from django.urls import reverse

from .. import calls, leads, routing, sms, texting
from ..models import CallRecord, CallSettings, Employee, LeadAlertSettings, Prospect, Snippet, TextMessage
from .common import DashboardBase

ENV = {"TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_AUTH_TOKEN": "tok", "TWILIO_FROM": "+15015550100"}


class Routing(DashboardBase):
    def setUp(self):
        super().setUp()
        self.a = Employee.objects.create(name="Ann", active=True)
        self.b = Employee.objects.create(name="Bob", active=True)
        self.c = Employee.objects.create(name="Cy", active=False)
        self.s = LeadAlertSettings.current()
        self.s.route_enabled = True
        self.s.save()
        self.s.route_to.set([self.a, self.b, self.c])

    def lead(self, n):
        return leads.request_estimate(f"Lead {n}", f"501-555-02{n:02d}", "", "1 Main", "Conway", "72032", "", "", False, "1.1.1.%d" % n, "Acme")["prospect"]

    def test_takes_turns_and_skips_inactive(self):
        owners = [self.lead(i).assigned_to for i in range(1, 5)]
        self.assertEqual(owners, [self.a, self.b, self.a, self.b])

    def test_off_means_unassigned(self):
        self.s.route_enabled = False
        self.s.save()
        self.assertIsNone(self.lead(1).assigned_to)

    def test_empty_pool(self):
        self.s.route_to.set([])
        self.assertIsNone(routing.next_rep())

    def test_hand_added_not_routed(self):
        p = Prospect.objects.create(name="Hand")
        self.assertIsNone(p.assigned_to)

    def test_setup_page_saves(self):
        self.client.force_login(self.boss)
        self.client.post(reverse("lead_alerts"), {"route_enabled": "on", "route_to": [str(self.a.pk)], "nudge_minutes": "30"})
        s = LeadAlertSettings.current()
        self.assertTrue(s.route_enabled)
        self.assertEqual(list(s.route_to.all()), [self.a])


class TextSnippets(DashboardBase):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.dict(os.environ, ENV), mock.patch.object(sms, "_post", return_value={"sid": "SM9"})):
            p.start()
            self.addCleanup(p.stop)
        s = CallSettings.current(); s.texting = True; s.save()
        self.p = Prospect.objects.create(name="Pat Lee", phone="501-555-0101")
        self.sn = Snippet.objects.filter(kind="text").first() or Snippet.objects.create(name="Check in", kind="text", body="Hi {first_name}, it's {rep}.")
        texting.ingest("+15015550101", "hello")
        self.client.force_login(self.boss)

    def test_send_text_snippet(self):
        r = self.client.post(reverse("snippet_send_text", args=[self.p.pk, self.sn.pk]), follow=True)
        self.assertContains(r, "Texted Pat Lee")
        self.assertTrue(TextMessage.objects.filter(direction="out", prospect=self.p).exists())
        self.assertIn("Pat", TextMessage.objects.filter(direction="out").first().body)

    def test_email_snippet_refused(self):
        em = Snippet.objects.create(name="E", kind="email", subject="s", body="b")
        self.assertEqual(self.client.post(reverse("snippet_send_text", args=[self.p.pk, em.pk])).status_code, 404)

    def test_get_404(self):
        self.assertEqual(self.client.get(reverse("snippet_send_text", args=[self.p.pk, self.sn.pk])).status_code, 404)

    def test_timeline_button_and_thread_picker(self):
        self.assertContains(self.client.get(reverse("prospect_timeline", args=[self.p.pk])), "Send this text")
        self.assertContains(self.client.get(reverse("text_thread", args=["15015550101"])), "Use a saved text")

    def test_opted_out_blocked(self):
        texting.ingest("+15015550101", "stop", "SMstop")
        r = self.client.post(reverse("snippet_send_text", args=[self.p.pk, self.sn.pk]), follow=True)
        self.assertContains(r, "not to get texts")


class Voicemail(DashboardBase):
    def setUp(self):
        super().setUp()
        s = CallSettings.current(); s.transcribe = True; s.save()

    def test_short_voicemail_is_written_out_but_short_call_is_not(self):
        vm = CallRecord.objects.create(direction="in", voicemail=True, recording_sid="RE1", recording_seconds=5, customer_number="+15015550101")
        call = CallRecord.objects.create(direction="out", answered=True, recording_sid="RE2", recording_seconds=5, customer_number="+15015550102")
        with mock.patch.object(calls, "fetch_audio", return_value=(200, {}, b"x")), mock.patch("core.voice.transcribe_call", return_value="Please call me back about the roof estimate"), \
                mock.patch("core.voice.summarize_call", return_value="Wants a callback."), mock.patch("core.voice.configured", return_value=True):
            self.assertEqual(calls.transcribe_call(vm), "done")
            self.assertEqual(calls.transcribe_call(call), "short")
