"""Tests: voice to text and the inspection screens (r173)."""
# ruff: noqa
import io
import os
import urllib.error
from datetime import timedelta
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import inspections as ins, voice
from ..demo import pipeline as demo_pipeline
from ..models import Inspection, InspectionArea, VoiceLog
from .common import PhotoBase

KEY = {"TRANSCRIBE_API_KEY": "test-key"}


def clip(name="clip.webm", size=2000, ctype="audio/webm"):
    return SimpleUploadedFile(name, b"x" * size, content_type=ctype)


class VoiceBase(PhotoBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, KEY)
        p.start()
        self.addCleanup(p.stop)
        self.calls = []

    def fake(self, text="Hail damage on the south slope.", boom=None):
        def _post(url, key, fields, filename, content_type, data, timeout=90):
            self.calls.append({"url": url, "key": key, "fields": fields, "filename": filename, "size": len(data)})
            if boom:
                raise boom
            return {"text": text}
        return mock.patch.object(voice, "_post", _post)


class TranscribeTests(VoiceBase):
    def test_success_logs_size_but_not_words(self):
        with self.fake("  Hail   damage \n on the south slope. "):
            text = voice.transcribe(self.office, b"a" * 3000, "clip.webm", "audio/webm", "note")
        self.assertEqual(text, "Hail damage on the south slope.")
        c = self.calls[0]
        self.assertEqual((c["url"], c["key"], c["filename"], c["size"]), (voice.DEFAULT_URL, "test-key", "clip.webm", 3000))
        self.assertEqual(c["fields"]["model"], voice.DEFAULT_MODEL)
        self.assertIn("flashing", c["fields"]["prompt"])
        log = VoiceLog.objects.get()
        self.assertEqual((log.user, log.audio_bytes, log.chars, log.ok, log.context), (self.office, 3000, 31, True, "note"))

    def test_env_overrides_url_and_model(self):
        with mock.patch.dict(os.environ, {"TRANSCRIBE_URL": "https://example.test/v1/audio/transcriptions", "TRANSCRIBE_MODEL": "whisper-large"}), self.fake():
            voice.transcribe(self.office, b"a" * 900)
        self.assertEqual((self.calls[0]["url"], self.calls[0]["fields"]["model"]), ("https://example.test/v1/audio/transcriptions", "whisper-large"))

    def test_bad_input(self):
        with self.fake():
            for data, name, msg in ((b"", "c.webm", "empty"), (b"a" * (voice.MAX_BYTES + 1), "c.webm", "too long"), (b"a" * 900, "c.exe", "not supported")):
                with self.assertRaisesMessage(voice.VoiceError, msg):
                    voice.transcribe(self.office, data, name)
        self.assertEqual(self.calls, [])

    def test_not_turned_on(self):
        with mock.patch.dict(os.environ, {"TRANSCRIBE_API_KEY": ""}), override_settings(DEMO_MODE=False):
            self.assertFalse(voice.enabled())
            with self.assertRaisesMessage(voice.VoiceError, "not turned on"):
                voice.transcribe(self.office, b"a" * 900)

    def test_demo_mode_answers_without_a_vendor(self):
        with mock.patch.dict(os.environ, {"TRANSCRIBE_API_KEY": ""}), override_settings(DEMO_MODE=True):
            self.assertTrue(voice.enabled())
            self.assertEqual(voice.transcribe(self.office, b"a" * 900), voice.DEMO_TEXT)

    def test_vendor_errors_have_plain_messages_and_retry_flags(self):
        def http(code):
            return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b""))
        cases = [(http(401), "not set up", False), (http(429), "busy", True), (http(400), "could not read", False), (http(500), "had a problem", True),
                 (urllib.error.URLError("down"), "Could not reach", True), (TimeoutError(), "Could not reach", True)]
        for boom, msg, retry in cases:
            with self.fake(boom=boom):
                with self.assertRaises(voice.VoiceError) as cm:
                    voice.transcribe(self.office, b"a" * 900)
            self.assertIn(msg, str(cm.exception))
            self.assertEqual(cm.exception.retry, retry)
        self.assertFalse(VoiceLog.objects.filter(ok=True).exists())
        self.assertNotIn("test-key", " ".join(VoiceLog.objects.values_list("error", flat=True)))

    def test_no_words(self):
        with self.fake(text="   "):
            with self.assertRaisesMessage(voice.VoiceError, "No words"):
                voice.transcribe(self.office, b"a" * 900)

    def test_hourly_limit_per_person(self):
        VoiceLog.objects.bulk_create([VoiceLog(user=self.office, audio_bytes=1) for _ in range(voice.PER_HOUR)])
        with self.fake():
            with self.assertRaisesMessage(voice.VoiceError, "lot of recordings"):
                voice.transcribe(self.office, b"a" * 900)
            self.assertEqual(voice.transcribe(self.sales, b"a" * 900), "Hail damage on the south slope.")      # someone else is not held up
        VoiceLog.objects.filter(user=self.office).update(created_at=timezone.now() - timedelta(hours=2))
        with self.fake():
            self.assertTrue(voice.transcribe(self.office, b"a" * 900))

    def test_multipart_request_is_built_correctly(self):
        seen = {}

        class R:
            def read(self):
                return b'{"text": "ok then"}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=0):
            seen["req"], seen["timeout"] = req, timeout
            return R()
        with mock.patch("urllib.request.urlopen", urlopen):
            out = voice._post("https://x.test/a", "k", {"model": "m", "prompt": "p"}, "clip.m4a", "audio/mp4", b"BYTES")
        self.assertEqual(out, {"text": "ok then"})
        req = seen["req"]
        self.assertEqual(req.get_header("Authorization"), "Bearer k")
        self.assertTrue(req.get_header("Content-type").startswith("multipart/form-data; boundary="))
        body = req.data
        for needle in (b'name="model"', b"\r\n\r\nm\r\n", b'name="prompt"', b'filename="clip.m4a"', b"Content-Type: audio/mp4", b"BYTES"):
            self.assertIn(needle, body)


class EndpointTests(VoiceBase):
    def test_login_and_method(self):
        self.assertEqual(self.client.post(reverse("voice_transcribe"), {"audio": clip()}).status_code, 302)
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get(reverse("voice_transcribe")).status_code, 405)

    def test_crew_can_dictate_and_gets_text(self):
        self.client.force_login(self.al_user)
        with self.fake("Loose flashing at the chimney."):
            r = self.client.post(reverse("voice_transcribe"), {"audio": clip(), "context": "note"})
        self.assertEqual(r.json(), {"ok": True, "text": "Loose flashing at the chimney."})

    def test_errors(self):
        self.client.force_login(self.office)
        r = self.client.post(reverse("voice_transcribe"), {})
        self.assertEqual(r.status_code, 400)
        with self.fake(boom=urllib.error.URLError("down")):
            r = self.client.post(reverse("voice_transcribe"), {"audio": clip()})
        self.assertEqual((r.status_code, r.json()["ok"], r.json()["retry"]), (503, False, True))
        with self.fake(boom=urllib.error.HTTPError("u", 400, "x", {}, io.BytesIO(b""))):
            r = self.client.post(reverse("voice_transcribe"), {"audio": clip()})
        self.assertEqual((r.status_code, r.json()["retry"]), (400, False))
        r = self.client.post(reverse("voice_transcribe"), {"audio": clip("c.exe")})
        self.assertEqual(r.status_code, 400)

    def test_notes_form_gets_the_mic_settings(self):
        self.client.force_login(self.office)
        page = self.client.get(reverse("customer_page", args=[self.job1.primary_contact_id]))
        self.assertContains(page, "core/voice.js")
        self.assertContains(page, '"voice": {"on": true')
        with mock.patch.dict(os.environ, {"TRANSCRIBE_API_KEY": ""}), override_settings(DEMO_MODE=False):
            page = self.client.get(reverse("customer_page", args=[self.job1.primary_contact_id]))
            self.assertContains(page, '"voice": {"on": false')


class InspectionLogicTests(VoiceBase):
    def test_start_makes_the_usual_areas(self):
        insp = ins.start(self.job1, self.office)
        self.assertEqual([a.name for a in insp.areas.all()], ins.DEFAULT_AREAS)
        self.assertEqual(insp.created_by, self.office)
        self.assertEqual(insp.inspector.user, self.office)
        self.assertIsNone(insp.completed_at)

    def test_area_rules(self):
        insp = ins.start(self.job1, self.office)
        a = insp.areas.first()
        ins.save_area(a, "damaged", "  Hail hits \n on the slope  ", " Roof  face ")
        a.refresh_from_db()
        self.assertEqual((a.condition, a.notes, a.name), ("damaged", "Hail hits\n on the slope", "Roof face"))
        with self.assertRaises(ins.InspectionError):
            ins.save_area(a, "terrible")
        with self.assertRaises(ins.InspectionError):
            ins.save_area(a, name="   ")
        ins.save_area(a, "")                                                            # clearing a rating is allowed
        a.refresh_from_db()
        self.assertEqual(a.condition, "")
        new = ins.add_area(insp, "North garage")
        self.assertEqual(new.sort_order, max(insp.areas.values_list("sort_order", flat=True)))
        with self.assertRaises(ins.InspectionError):
            ins.add_area(insp, " ")
        InspectionArea.objects.bulk_create([InspectionArea(inspection=insp, name=f"x{i}") for i in range(ins.MAX_AREAS)])
        with self.assertRaises(ins.InspectionError):
            ins.add_area(insp, "one too many")

    def test_progress_worst_and_complete(self):
        insp = ins.start(self.job1, self.office)
        self.assertEqual((ins.progress(insp), ins.worst(insp)), ({"total": 10, "rated": 0}, ""))
        a, b, c = list(insp.areas.all()[:3])
        ins.save_area(a, "good"); ins.save_area(b, "poor"); ins.save_area(c, "na")
        self.assertEqual((ins.progress(insp)["rated"], ins.worst(insp)), (3, "poor"))
        ins.save_area(c, "damaged")
        self.assertEqual(ins.worst(insp), "damaged")
        ins.set_complete(insp, True)
        self.assertIsNotNone(insp.completed_at)
        ins.set_complete(insp, False)
        self.assertIsNone(insp.completed_at)
        self.assertEqual(len(ins.for_job(self.job1)), 1)

    def test_summary_is_cleaned_and_capped(self):
        insp = ins.start(self.job1, self.office)
        ins.save_summary(insp, " " + "x" * 9000, "  damage  ")
        insp.refresh_from_db()
        self.assertEqual((len(insp.findings), insp.damage_notes), (8000, "damage"))


class InspectionPageTests(VoiceBase):
    def setUp(self):
        super().setUp()
        self.insp = ins.start(self.job1, self.office)
        self.area = self.insp.areas.first()

    def test_who_may_start_and_see(self):
        url = reverse("inspection_start", args=[self.job1.pk])
        self.client.force_login(self.cy_user)                                         # crew with no visit on the job
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertEqual(self.client.get(reverse("inspection_page", args=[self.insp.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("inspections")).status_code, 403)
        self.client.force_login(self.al_user)                                         # crew on a visit at this job
        self.assertEqual(self.client.get(reverse("inspection_page", args=[self.insp.pk])).status_code, 200)
        r = self.client.post(url)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Inspection.objects.filter(job=self.job1).count(), 2)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(url).status_code, 302)

    def test_page_has_the_fields_and_mic(self):
        self.client.force_login(self.office)
        r = self.client.get(reverse("inspection_page", args=[self.insp.pk]))
        self.assertContains(r, 'id="inspection"')
        self.assertContains(r, "Roof surface")
        self.assertContains(r, 'data-key="insp-%d-area-%d"' % (self.insp.pk, self.area.pk))
        self.assertContains(r, "core/voice.js")
        self.assertContains(r, '"on": true')
        self.assertContains(r, "0 of 10 areas rated")

    def test_autosave_endpoints(self):
        self.client.force_login(self.office)
        r = self.client.post(reverse("inspection_area_save", args=[self.area.pk]), {"condition": "poor", "notes": "Lifted tabs"})
        self.assertEqual(r.json(), {"ok": True, "progress": {"total": 10, "rated": 1}})
        self.area.refresh_from_db()
        self.assertEqual((self.area.condition, self.area.notes), ("poor", "Lifted tabs"))
        self.client.post(reverse("inspection_area_save", args=[self.area.pk]), {"name": "Main roof"})
        self.area.refresh_from_db()
        self.assertEqual((self.area.name, self.area.notes), ("Main roof", "Lifted tabs"))               # fields not sent are left alone
        bad = self.client.post(reverse("inspection_area_save", args=[self.area.pk]), {"condition": "awful"})
        self.assertEqual(bad.status_code, 400)
        self.client.post(reverse("inspection_save", args=[self.insp.pk]), {"findings": "Overall bad", "damage_notes": "Hail"})
        self.insp.refresh_from_db()
        self.assertEqual((self.insp.findings, self.insp.damage_notes), ("Overall bad", "Hail"))
        self.client.post(reverse("inspection_save", args=[self.insp.pk]), {"findings": "Changed"})          # damage notes untouched when not sent
        self.insp.refresh_from_db()
        self.assertEqual((self.insp.findings, self.insp.damage_notes), ("Changed", "Hail"))
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.post(reverse("inspection_area_save", args=[self.area.pk]), {"condition": "good"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("inspection_save", args=[self.insp.pk]), {"findings": "x"}).status_code, 403)

    def test_add_remove_area_and_complete(self):
        self.client.force_login(self.office)
        r = self.client.post(reverse("inspection_area_add", args=[self.insp.pk]), {"name": "Shed roof"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(self.insp.areas.filter(name="Shed roof").exists())
        self.client.post(reverse("inspection_area_add", args=[self.insp.pk]), {"name": ""})
        self.client.post(reverse("inspection_area_delete", args=[self.area.pk]))
        self.assertFalse(InspectionArea.objects.filter(pk=self.area.pk).exists())
        r = self.client.post(reverse("inspection_complete", args=[self.insp.pk]))
        self.assertRedirects(r, reverse("inspection_report", args=[self.insp.pk]))
        self.insp.refresh_from_db()
        self.assertIsNotNone(self.insp.completed_at)
        self.client.post(reverse("inspection_complete", args=[self.insp.pk]), {"action": "reopen"})
        self.insp.refresh_from_db()
        self.assertIsNone(self.insp.completed_at)

    def test_report_shows_what_was_recorded(self):
        ins.save_area(self.area, "damaged", "Hail hits on the south slope")
        ins.save_summary(self.insp, "Replace the roof.", "12 hits per square")
        self.client.force_login(self.office)
        r = self.client.get(reverse("inspection_report", args=[self.insp.pk]))
        for text in ("Roof inspection report", "Replace the roof.", "Hail hits on the south slope", "Damaged", "12 hits per square", self.job1.primary_contact.name):
            self.assertContains(r, text)
        self.assertNotContains(r, "Gutters and drainage")                                   # unrated, empty areas stay off the report
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(reverse("inspection_report", args=[self.insp.pk])).status_code, 403)

    def test_list_job_card_and_sidebar(self):
        self.client.force_login(self.office)
        r = self.client.get(reverse("inspections"))
        self.assertContains(r, 'id="inspections"')
        self.assertContains(r, reverse("inspection_page", args=[self.insp.pk]))
        self.assertContains(self.client.get(reverse("inspections") + "?show=open"), reverse("inspection_page", args=[self.insp.pk]))
        card = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(card, 'id="jo-inspections"')
        self.assertContains(card, "Start an inspection")
        self.assertContains(self.client.get(reverse("schedule_board")), "Inspections")
        ins.set_complete(self.insp, True)
        self.assertNotContains(self.client.get(reverse("inspections") + "?show=open"), reverse("inspection_page", args=[self.insp.pk]))

    def test_roles_include_the_new_model(self):
        from ..roles import ROLE_TABLE, _expand
        self.assertEqual(_expand(ROLE_TABLE["office"])["inspectionarea"], "vacd")
        self.assertIn("inspectionarea", _expand(ROLE_TABLE["sales"]))
        self.assertNotIn("inspectionarea", _expand(ROLE_TABLE["dispatcher"]))


class DemoTests(PhotoBase):
    def test_demo_inspections(self):
        demo_pipeline.add_inspections()
        n = Inspection.objects.count()
        self.assertEqual(demo_pipeline.add_inspections(), n)                                 # safe to run twice
        self.assertTrue(Inspection.objects.filter(completed_at__isnull=False).exists())
        self.assertTrue(Inspection.objects.filter(completed_at__isnull=True).exists())
