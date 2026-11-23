"""Tests: call transcripts and summaries (core/calls.py, core/voice.py), with Twilio and the speech service faked."""
import os
import urllib.error
from unittest import mock

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import calls, claude, voice
from ..models import CallRecord, CallSettings, Prospect
from .common import DashboardBase

ENV = {"TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_AUTH_TOKEN": "tok", "TWILIO_FROM": "+15015550100", "TRANSCRIBE_API_KEY": "sk-test", "ANTHROPIC_API_KEY": "sk-ant-test"}
WORDS = "Hi this is Pat. I had hail damage last week and want someone to come look at the roof. Can you come Thursday at ten? Yes that works, see you then."


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        s = CallSettings.current()
        s.enabled, s.transcribe = True, True
        s.save()
        self.p = Prospect.objects.create(name="Pat Lee", phone="501-555-0101")
        self.rec = CallRecord.objects.create(direction="out", prospect=self.p, answered=True, status="answered", duration_seconds=90,
                                             recording_sid="RE1", recording_seconds=80, customer_number="+15015550101")
        self.audio = mock.patch.object(calls, "_request", return_value=(200, {}, b"mp3bytes"))
        self.audio.start()
        self.addCleanup(self.audio.stop)
        self.asr = mock.patch.object(voice, "_post", return_value={"text": WORDS})
        self.asr_mock = self.asr.start()
        self.addCleanup(self.asr.stop)
        self.chat = mock.patch.object(claude, "_request", return_value={"content": [{"type": "text", "text": "Pat wants a roof look after hail.\nNext step: visit Thursday 10."}]})
        self.chat_mock = self.chat.start()
        self.addCleanup(self.chat.stop)
        self.client.force_login(self.boss)


class TranscribeTests(Base):
    def test_writes_out_and_summarises(self):
        self.assertEqual(calls.transcribe_call(self.rec), "done")
        self.rec.refresh_from_db()
        self.assertEqual(self.rec.transcript, WORDS)
        self.assertIn("Next step", self.rec.call_summary)
        self.assertIsNotNone(self.rec.transcribed_at)
        fields = self.asr_mock.call_args[0][2]
        self.assertIn("roofing", fields["prompt"])
        self.assertIn(WORDS[:40], self.chat_mock.call_args[0][0]["messages"][0]["content"])

    def test_off_means_nothing_is_sent(self):
        s = CallSettings.current()
        s.transcribe = False
        s.save()
        with self.assertRaises(calls.CallError):
            calls.transcribe_call(self.rec)
        self.asr_mock.assert_not_called()

    def test_short_recordings_are_skipped(self):
        self.rec.recording_seconds = 4
        self.rec.save()
        self.assertEqual(calls.transcribe_call(self.rec), "short")
        self.asr_mock.assert_not_called()

    def test_too_few_words_gets_no_summary(self):
        self.asr_mock.return_value = {"text": "Hello? Hello?"}
        calls.transcribe_call(self.rec)
        self.rec.refresh_from_db()
        self.assertEqual((self.rec.transcript, self.rec.call_summary, self.rec.transcript_status), ("Hello? Hello?", "", "done"))
        self.chat_mock.assert_not_called()

    def test_busy_service_is_retried_then_given_up(self):
        self.asr_mock.side_effect = urllib.error.HTTPError("u", 429, "busy", {}, None)
        for _ in range(2):
            self.assertEqual(calls.transcribe_call(self.rec), "failed")
            self.rec.refresh_from_db()
            self.assertEqual(self.rec.transcript_status, "")
        calls.transcribe_call(self.rec)
        self.rec.refresh_from_db()
        self.assertEqual((self.rec.transcript_status, self.rec.transcript_tries), ("failed", 3))

    def test_a_bad_key_gives_up_at_once(self):
        self.asr_mock.side_effect = urllib.error.HTTPError("u", 401, "no", {}, None)
        calls.transcribe_call(self.rec)
        self.rec.refresh_from_db()
        self.assertEqual(self.rec.transcript_status, "failed")
        self.assertIn("key", self.rec.transcript_error)

    def test_the_hourly_sweep_does_pending_calls_only(self):
        done = CallRecord.objects.create(direction="in", recording_sid="RE2", recording_seconds=60, transcript_status="done", transcript="x")
        old = CallRecord.objects.create(direction="in", recording_sid="RE3", recording_seconds=60, started_at=timezone.now() - timezone.timedelta(days=9))
        self.assertEqual(calls.transcribe_pending(), 1)
        self.rec.refresh_from_db(), done.refresh_from_db(), old.refresh_from_db()
        self.assertEqual((self.rec.transcript_status, done.transcript, old.transcript_status), ("done", "x", ""))

    def test_recording_done_starts_it_only_when_on(self):
        with mock.patch.object(calls, "_spawn") as sp:
            calls.recording_done(self.rec, {"RecordingSid": "RE9", "RecordingDuration": "50"})
            sp.assert_called_once_with(self.rec.pk)
            s = CallSettings.current()
            s.transcribe = False
            s.save()
            calls.recording_done(self.rec, {"RecordingSid": "RE9", "RecordingDuration": "50"})
            sp.assert_called_once()

    def test_the_words_go_when_the_recording_is_purged(self):
        calls.transcribe_call(self.rec)
        self.rec.started_at = timezone.now() - timezone.timedelta(days=800)
        self.rec.save()
        self.assertEqual(calls.purge(), 1)
        self.rec.refresh_from_db()
        self.assertEqual((self.rec.transcript, self.rec.call_summary, self.rec.transcript_status), ("", "", "gone"))

    @override_settings(DEMO_MODE=True)
    def test_demo_mode_without_a_key(self):
        with mock.patch.dict(os.environ, {"TRANSCRIBE_API_KEY": ""}):
            self.assertEqual(calls.transcribe_call(self.rec), "done")
        self.rec.refresh_from_db()
        self.assertEqual(self.rec.transcript, voice.DEMO_CALL_TEXT)
        self.asr_mock.assert_not_called()


class PageTests(Base):
    def test_calls_page_shows_summary_transcript_and_searches(self):
        calls.transcribe_call(self.rec)
        html = self.client.get(reverse("calls")).content.decode()
        for want in ("Summary:", "Pat wants a roof look", "Show what was said", "hail damage", "Search what was said"):
            self.assertIn(want, html)
        self.assertIn("hail damage", self.client.get(reverse("calls"), {"q": "hail"}).content.decode())
        self.assertNotIn("Show what was said", self.client.get(reverse("calls"), {"q": "zebra"}).content.decode())

    def test_calls_page_offers_write_it_out(self):
        html = self.client.get(reverse("calls")).content.decode()
        self.assertIn("Write it out", html)
        with mock.patch.object(calls, "_spawn") as sp:
            r = self.client.post(reverse("call_transcribe", args=[self.rec.pk]))
            self.assertEqual(r.status_code, 302)
            sp.assert_called_once_with(self.rec.pk)

    def test_off_hides_the_button_and_refuses(self):
        s = CallSettings.current()
        s.transcribe = False
        s.save()
        self.assertNotIn("Write it out", self.client.get(reverse("calls")).content.decode())
        with mock.patch.object(calls, "_spawn") as sp:
            self.client.post(reverse("call_transcribe", args=[self.rec.pk]))
            sp.assert_not_called()

    def test_only_people_who_can_hear_calls_can_use_it(self):
        self.limited_user("view_prospect")
        self.assertEqual(self.client.get(reverse("calls")).status_code, 403)
        self.assertEqual(self.client.post(reverse("call_transcribe", args=[self.rec.pk])).status_code, 403)

    def test_settings_page_saves_the_box(self):
        s = CallSettings.current()
        s.transcribe = False
        s.save()
        html = self.client.get(reverse("call_settings")).content.decode()
        self.assertIn("Write out what was said", html)
        self.client.post(reverse("call_settings"), {"enabled": "on", "transcribe": "on", "notice": "This call may be recorded.", "retention_months": "12"})
        self.assertTrue(CallSettings.current().transcribe)
        self.client.post(reverse("call_settings"), {"enabled": "on", "notice": "This call may be recorded.", "retention_months": "12"})
        self.assertFalse(CallSettings.current().transcribe)

    def test_prospect_timeline_shows_the_summary_to_listeners_only(self):
        calls.transcribe_call(self.rec)
        url = reverse("prospect_timeline", args=[self.p.pk])
        html = self.client.get(url).content.decode()
        self.assertIn("Pat wants a roof look", html)
        self.assertIn("Show what was said", html)
        self.limited_user("view_prospect")
        html = self.client.get(url).content.decode()
        self.assertNotIn("Pat wants a roof look", html)
        self.assertNotIn("hail damage", html)
