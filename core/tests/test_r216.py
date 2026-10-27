"""Tests: calling through Topside (core/calls.py, core/call_views.py), with Twilio faked."""
import os
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import calls
from ..models import BrandSettings, CallListen, CallRecord, CallSettings, Communication, Employee, Prospect
from .common import DashboardBase

ENV = {"TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_AUTH_TOKEN": "tok", "TWILIO_FROM": "+15015550100"}
BASE = "https://app.example.com"


@override_settings(PUBLIC_URL=BASE)
class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        s = CallSettings.current()
        s.enabled = True
        s.save()
        b = BrandSettings.objects.first() or BrandSettings.objects.create()
        b.company_phone = "(501) 555-0199"
        b.save()
        self.emp = Employee.objects.create(name="Ann", role="sales", phone="(501) 555-0111", user=self.boss)
        self.job_ = self.job("estimate", name="Pat", address="1 Elm")
        self.contact = self.job_.primary_contact
        self.contact.phone = "(501) 555-0123"
        self.contact.save()
        self.sent = []
        q = mock.patch.object(calls, "_post", side_effect=lambda url, f: self.sent.append((url, f)) or {"sid": "CA1"})
        q.start()
        self.addCleanup(q.stop)

    def hook(self, path, **params):
        url = BASE + path
        return self.client.post(path, params, HTTP_X_TWILIO_SIGNATURE=calls.signature(url, params, "tok"))


class OutboundTests(Base):
    def test_call_button_rings_staff_first(self):
        r = self.client.post(reverse("call_start"), {"job": self.job_.pk})
        self.assertEqual(r.status_code, 302)
        url, f = self.sent[0]
        self.assertTrue(url.endswith("/Calls.json"))
        self.assertEqual(f["To"], "+15015550111")
        rec = CallRecord.objects.get()
        self.assertEqual((rec.customer_number, rec.call_sid, rec.job_id), ("+15015550123", "CA1", self.job_.pk))
        self.assertIn(f"/voice/connect/{rec.pk}/", f["Url"])

    def test_needs_own_phone(self):
        self.emp.phone = ""
        self.emp.save()
        self.client.post(reverse("call_start"), {"job": self.job_.pk})
        self.assertFalse(CallRecord.objects.exists())
        self.assertFalse(self.sent)

    def test_off_or_unconfigured_does_nothing(self):
        s = CallSettings.current()
        s.enabled = False
        s.save()
        self.client.post(reverse("call_start"), {"job": self.job_.pk})
        self.assertFalse(CallRecord.objects.exists())

    def test_button_shows_only_when_ready(self):
        url = reverse("job_overview", args=[self.job_.pk])
        self.assertContains(self.client.get(url), 'id="jo-call"')
        s = CallSettings.current()
        s.enabled = False
        s.save()
        self.assertNotContains(self.client.get(url), 'id="jo-call"')

    def test_connect_twiml_records_and_whispers(self):
        self.client.post(reverse("call_start"), {"job": self.job_.pk})
        rec = CallRecord.objects.get()
        r = self.hook(f"/voice/connect/{rec.pk}/", CallSid="CA1")
        body = r.content.decode()
        self.assertIn('record="record-from-answer-dual"', body)
        self.assertIn("<Number", body)
        self.assertIn("+15015550123", body)
        self.assertIn(f"{BASE}/voice/whisper/", body)
        self.assertIn("may be recorded", self.hook("/voice/whisper/").content.decode())

    def test_answered_call_is_logged_on_the_job(self):
        self.client.post(reverse("call_start"), {"job": self.job_.pk})
        rec = CallRecord.objects.get()
        self.hook(f"/voice/dialed/{rec.pk}/", DialCallStatus="completed", DialCallDuration="192")
        self.hook(f"/voice/recorded/{rec.pk}/", RecordingSid="RE1", RecordingDuration="190")
        rec.refresh_from_db()
        self.assertTrue(rec.answered and rec.logged and rec.has_recording)
        c = Communication.objects.get()
        self.assertEqual((c.channel, c.direction, c.by_staff, c.job_id), ("call", "out", True, self.job_.pk))
        self.assertIn("3 min 12 s", c.body)
        self.hook(f"/voice/status/{rec.pk}/", CallStatus="completed", CallDuration="200")
        self.assertEqual(Communication.objects.count(), 1)

    def test_no_answer_is_logged(self):
        self.client.post(reverse("call_start"), {"job": self.job_.pk})
        rec = CallRecord.objects.get()
        self.hook(f"/voice/dialed/{rec.pk}/", DialCallStatus="no-answer", DialCallDuration="0")
        self.assertIn("no answer", Communication.objects.get().body)

    def test_estimator_never_picked_up(self):
        self.client.post(reverse("call_start"), {"job": self.job_.pk})
        rec = CallRecord.objects.get()
        self.hook(f"/voice/status/{rec.pk}/", CallStatus="no-answer", CallDuration="0")
        rec.refresh_from_db()
        self.assertEqual(rec.status, "no-answer")
        self.assertEqual(Communication.objects.count(), 1)

    def test_prospect_call_goes_to_notes(self):
        pr = Prospect.objects.create(name="Lee", phone="(501) 555-0188")
        self.client.post(reverse("call_start"), {"prospect": pr.pk})
        rec = CallRecord.objects.get()
        self.hook(f"/voice/dialed/{rec.pk}/", DialCallStatus="completed", DialCallDuration="60")
        pr.refresh_from_db()
        self.assertIn("through Topside", pr.notes)
        self.assertIsNotNone(pr.first_contact_at)


class InboundTests(Base):
    def test_known_caller_rings_company_phone(self):
        r = self.hook("/voice/incoming/", From="+15015550123", CallSid="CAin")
        body = r.content.decode()
        self.assertIn("+15015550199", body)
        self.assertIn("record-from-answer-dual", body)
        rec = CallRecord.objects.get()
        self.assertEqual((rec.direction, rec.job_id, rec.contact_id), ("in", self.job_.pk, self.contact.pk))

    def test_unanswered_goes_to_voicemail_then_logs(self):
        self.hook("/voice/incoming/", From="+15015550123", CallSid="CAin")
        rec = CallRecord.objects.get()
        r = self.hook(f"/voice/dialed/{rec.pk}/", DialCallStatus="no-answer", DialCallDuration="0")
        self.assertIn("<Record", r.content.decode())
        self.assertFalse(Communication.objects.exists())
        self.hook(f"/voice/recorded/{rec.pk}/", RecordingSid="REvm", RecordingDuration="22")
        c = Communication.objects.get()
        self.assertEqual((c.direction, c.by_staff), ("in", False))
        self.assertIn("Voicemail left", c.body)

    def test_hangup_before_message_is_swept(self):
        self.hook("/voice/incoming/", From="+15015550123", CallSid="CAin")
        rec = CallRecord.objects.get()
        self.hook(f"/voice/dialed/{rec.pk}/", DialCallStatus="no-answer", DialCallDuration="0")
        CallRecord.objects.update(started_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(calls.sweep(), 1)
        self.assertIn("Missed call", Communication.objects.get().body)
        self.assertEqual(calls.sweep(), 0)

    def test_unknown_caller_still_recorded(self):
        self.hook("/voice/incoming/", From="+15015559999", CallSid="CAx")
        rec = CallRecord.objects.get()
        self.assertIsNone(rec.job_id)
        self.assertEqual(rec.customer_number, "+15015559999")

    def test_no_company_phone_means_voicemail(self):
        BrandSettings.objects.update(company_phone="")
        r = self.hook("/voice/incoming/", From="+15015550123", CallSid="CAy")
        self.assertIn("<Record", r.content.decode())


class SecurityTests(Base):
    def test_unsigned_or_forged_is_refused(self):
        self.assertEqual(self.client.post("/voice/incoming/", {"From": "+1"}).status_code, 403)
        self.assertEqual(self.client.post("/voice/incoming/", {"From": "+1"}, HTTP_X_TWILIO_SIGNATURE="nope").status_code, 403)
        self.assertEqual(self.client.get("/voice/incoming/").status_code, 405)
        self.assertFalse(CallRecord.objects.exists())

    def test_signature_is_hmac_sha1_of_url_plus_sorted_params(self):
        import base64, hashlib, hmac
        params = {"To": "+18005551212", "CallSid": "CA1", "From": "+14158675310"}
        want = base64.b64encode(hmac.new(b"12345", b"https://x.com/a?b=1CallSidCA1From+14158675310To+18005551212", hashlib.sha1).digest()).decode()
        self.assertEqual(calls.signature("https://x.com/a?b=1", params, "12345"), want)


class PlaybackTests(Base):
    def rec(self):
        return CallRecord.objects.create(direction="out", job=self.job_, contact=self.contact, employee=self.emp, recording_sid="REabc", answered=True, status="answered", duration_seconds=30)

    def test_play_through_topside_and_audit(self):
        r = self.rec()
        with mock.patch.object(calls, "_request", return_value=(200, {}, b"MP3")) as m:
            resp = self.client.get(reverse("call_audio", args=[r.pk]))
        self.assertEqual((resp.status_code, resp.content), (200, b"MP3"))
        self.assertIn("Recordings/REabc.mp3", m.call_args[0][1])
        self.assertEqual(CallListen.objects.get().user, self.boss)

    def test_page_lists_calls(self):
        self.rec()
        self.assertContains(self.client.get(reverse("calls")), "Ann")
        self.assertContains(self.client.get(reverse("calls") + "?way=in"), "No calls")

    def test_only_leadership_hears(self):
        r = self.rec()
        u = self.limited_user("view_job", "change_job")
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("calls")).status_code, 403)
        self.assertEqual(self.client.get(reverse("call_audio", args=[r.pk])).status_code, 403)

    def test_deleted_recording_not_playable(self):
        r = self.rec()
        r.recording_deleted_at = timezone.now()
        r.save()
        self.assertEqual(self.client.get(reverse("call_audio", args=[r.pk])).status_code, 404)


class RetentionAndSettingsTests(Base):
    def test_purge_old_recordings(self):
        old = CallRecord.objects.create(direction="out", recording_sid="REold", started_at=timezone.now() - timedelta(days=400))
        new = CallRecord.objects.create(direction="out", recording_sid="REnew", started_at=timezone.now() - timedelta(days=10))
        with mock.patch.object(calls, "_request", return_value=(204, {}, b"")) as m:
            self.assertEqual(calls.purge(), 1)
        self.assertEqual(m.call_args[0][0], "DELETE")
        old.refresh_from_db()
        new.refresh_from_db()
        self.assertIsNotNone(old.recording_deleted_at)
        self.assertIsNone(new.recording_deleted_at)

    def test_keep_forever(self):
        s = CallSettings.current()
        s.retention_months = 0
        s.save()
        CallRecord.objects.create(direction="out", recording_sid="RE1", started_at=timezone.now() - timedelta(days=900))
        self.assertEqual(calls.purge(), 0)

    def test_settings_page_saves_and_shows_webhook(self):
        r = self.client.get(reverse("call_settings"))
        self.assertContains(r, f"{BASE}/voice/incoming/")
        self.client.post(reverse("call_settings"), {"notice": "Calls are recorded.", "retention_months": "6"})
        s = CallSettings.current()
        self.assertEqual((s.enabled, s.notice, s.retention_months), (False, "Calls are recorded.", 6))

    def test_settings_need_permission(self):
        self.client.force_login(self.limited_user("view_job"))
        self.assertEqual(self.client.get(reverse("call_settings")).status_code, 403)
