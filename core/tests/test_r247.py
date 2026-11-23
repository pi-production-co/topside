"""Tests: the writing helper for leads and texting from a lead's page (r247), with the AI service faked."""
import os
from unittest import mock

from django.urls import reverse

from .. import ai_assist, claude, sms, texting
from ..models import CallSettings, Prospect, TextMessage
from .common import DashboardBase

ENV = {"TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_AUTH_TOKEN": "tok", "TWILIO_FROM": "+15015550100", "ANTHROPIC_API_KEY": "sk-ant-test"}


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.dict(os.environ, ENV), mock.patch.object(sms, "_post", return_value={"sid": "SM7"})):
            p.start()
            self.addCleanup(p.stop)
        s = CallSettings.current(); s.ai_assist = True; s.texting = True; s.save()
        self.p = Prospect.objects.create(name="Pat Lee", phone="501-555-0101", email="pat@example.com", notes="Hail damage on the back slope.")
        self.chat = mock.patch.object(claude, "_request", return_value={"content": [{"type": "text", "text": "Subject: Your roof visit\n\nHi Pat, can we come Thursday?"}]})
        self.chat_mock = self.chat.start()
        self.addCleanup(self.chat.stop)
        self.client.force_login(self.boss)


class Helper(Base):
    def test_summary_saved_and_shown(self):
        self.chat_mock.return_value = {"content": [{"type": "text", "text": "Wants a hail inspection.\nNext: book a visit."}]}
        r = self.client.post(reverse("lead_summarize", args=[self.p.pk]), follow=True)
        self.assertContains(r, "Wants a hail inspection.")
        self.p.refresh_from_db()
        self.assertIsNotNone(self.p.ai_summary_at)
        sent = self.chat_mock.call_args[0][0]["messages"][0]["content"]
        self.assertIn("Hail damage on the back slope", sent)

    def test_email_draft_prefills_reply(self):
        r = self.client.post(reverse("lead_draft", args=[self.p.pk]), {"kind": "email", "instruction": "ask for a day"}, follow=True)
        self.assertContains(r, "Hi Pat, can we come Thursday?")
        self.assertContains(r, 'value="Your roof visit"')
        self.assertIn("ask for a day", self.chat_mock.call_args[0][0]["messages"][0]["content"])
        self.assertEqual(TextMessage.objects.count(), 0)

    def test_draft_is_shown_once(self):
        self.client.post(reverse("lead_draft", args=[self.p.pk]), {"kind": "text"})
        self.assertContains(self.client.get(reverse("prospect_timeline", args=[self.p.pk])), "can we come Thursday")
        self.assertNotContains(self.client.get(reverse("prospect_timeline", args=[self.p.pk])), "can we come Thursday")

    def test_off_blocks_and_hides(self):
        s = CallSettings.current(); s.ai_assist = False; s.save()
        r = self.client.post(reverse("lead_summarize", args=[self.p.pk]), follow=True)
        self.assertContains(r, "turned off")
        self.assertNotContains(r, "Writing helper")

    def test_no_key_message(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            with self.assertRaises(ai_assist.AiError):
                ai_assist.summarize(self.p)

    def test_service_error_readable(self):
        import urllib.error
        self.chat_mock.side_effect = urllib.error.URLError("down")
        r = self.client.post(reverse("lead_summarize", args=[self.p.pk]), follow=True)
        self.assertContains(r, "Could not reach")

    def test_needs_edit_permission(self):
        self.client.force_login(self.limited_user("view_prospect"))
        self.assertEqual(self.client.post(reverse("lead_summarize", args=[self.p.pk])).status_code, 403)

    def test_get_not_allowed(self):
        self.assertEqual(self.client.get(reverse("lead_draft", args=[self.p.pk])).status_code, 405)


class TextFromLeadPage(Base):
    def test_send_text(self):
        texting.ingest("+15015550101", "hi")
        r = self.client.post(reverse("lead_text", args=[self.p.pk]), {"body": "Thursday works"}, follow=True)
        self.assertContains(r, "Texted Pat Lee")
        self.assertTrue(TextMessage.objects.filter(direction="out", body="Thursday works", prospect=self.p).exists())

    def test_box_hidden_when_opted_out(self):
        self.p.sms_opt_out = True; self.p.save()
        self.assertNotContains(self.client.get(reverse("prospect_timeline", args=[self.p.pk])), "Text them")

    def test_blocked_without_consent_message(self):
        from ..models import BrandSettings
        b = BrandSettings.objects.first() or BrandSettings.objects.create()
        b.texts_need_consent = True; b.save()
        r = self.client.post(reverse("lead_text", args=[self.p.pk]), {"body": "hello"}, follow=True)
        self.assertContains(r, "has not agreed")
