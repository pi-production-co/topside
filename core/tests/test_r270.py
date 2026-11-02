"""Tests: intake questions and photos on the public Request an estimate page (core/intake.py)."""
# ruff: noqa
import io
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .. import intake
from ..models import IntakeAnswer, IntakeQuestion, Prospect, ProspectPhoto
from .common import DashboardBase

TMP = tempfile.mkdtemp()


def png():
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (40, 30), (200, 30, 30)).save(b, "PNG")
    return SimpleUploadedFile("roof.png", b.getvalue(), content_type="image/png")


@override_settings(MEDIA_ROOT=TMP)
class Base(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP, ignore_errors=True)

    def setUp(self):
        IntakeQuestion.objects.all().delete()
        self.leak = IntakeQuestion.objects.create(label="Leaking now?", kind="yesno", required=True, sort_order=1)
        self.age = IntakeQuestion.objects.create(label="Roof age", kind="choice", choices="New\nOld", sort_order=2)
        self.gate = IntakeQuestion.objects.create(label="Access notes", kind="long", sort_order=3)
        self.off = IntakeQuestion.objects.create(label="Retired", kind="text", active=False)
        self.c = Client()
        self.url = reverse("request_estimate")

    def post(self, **kw):
        d = {"name": "Pat Doe", "phone": "(501) 555-0188", "email": "pat@example.com", "need": "repair", f"q_{self.leak.pk}": "Yes", f"q_{self.age.pk}": "Old", f"q_{self.gate.pk}": "Dog in the yard"}
        d.update(kw)
        return self.c.post(self.url, d)


class FormTests(Base):
    def test_page_shows_active_questions_and_photo_box(self):
        r = self.c.get(self.url)
        self.assertContains(r, "Leaking now?")
        self.assertContains(r, "Roof age")
        self.assertNotContains(r, "Retired")
        self.assertContains(r, 'type="file" name="photos"')
        self.assertContains(r, 'enctype="multipart/form-data"')

    def test_answers_saved_and_in_notes(self):
        r = self.post()
        self.assertContains(r, "we got your request")
        p = Prospect.objects.get()
        self.assertEqual([(a.label, a.answer) for a in p.intake_answers.all()], [("Leaking now?", "Yes"), ("Roof age", "Old"), ("Access notes", "Dog in the yard")])
        self.assertIn("Leaking now?: Yes", p.notes)

    def test_required_question_blocks_and_keeps_entries(self):
        r = self.post(**{f"q_{self.leak.pk}": ""})
        self.assertContains(r, "Please answer: Leaking now?")
        self.assertContains(r, "Dog in the yard")
        self.assertEqual(Prospect.objects.count(), 0)

    def test_bad_choice_value_is_dropped(self):
        self.post(**{f"q_{self.age.pk}": "Hacked"})
        self.assertEqual(IntakeAnswer.objects.filter(label="Roof age").count(), 0)

    def test_photos_saved_and_junk_skipped(self):
        r = self.c.post(self.url, {"name": "Pat", "phone": "(501) 555-0188", f"q_{self.leak.pk}": "No", "photos": [png(), SimpleUploadedFile("x.png", b"not a picture", content_type="image/png")]})
        self.assertContains(r, "could not be used")
        self.assertEqual(ProspectPhoto.objects.count(), 1)

    def test_photo_limit(self):
        self.c.post(self.url, {"name": "Pat", "phone": "(501) 555-0188", f"q_{self.leak.pk}": "No", "photos": [png() for _ in range(9)]})
        self.assertEqual(ProspectPhoto.objects.count(), intake.MAX_PHOTOS)

    def test_robot_box_saves_nothing(self):
        self.post(website="spam.example")
        self.assertEqual(Prospect.objects.count(), 0)

    def test_old_answers_survive_question_edits(self):
        self.post()
        self.leak.delete()
        self.assertEqual(IntakeAnswer.objects.filter(label="Leaking now?").count(), 1)

    def test_repeat_request_adds_more_answers(self):
        self.post()
        self.post(**{f"q_{self.age.pk}": "New"})
        self.assertEqual(Prospect.objects.count(), 1)
        self.assertEqual(IntakeAnswer.objects.filter(label="Roof age").count(), 2)


@override_settings(MEDIA_ROOT=TMP)
class StaffTests(DashboardBase):
    def test_prospect_page_shows_answers_and_photos(self):
        p = Prospect.objects.create(name="Pat Doe")
        IntakeAnswer.objects.create(prospect=p, label="Leaking now?", answer="Yes")
        r = self.client.get(reverse("admin:core_prospect_change", args=[p.pk]))
        self.assertContains(r, "What they told us on the request form")
        self.assertContains(r, "Leaking now?")

    def test_setup_page_and_seed(self):
        self.assertEqual(self.client.get(reverse("admin:core_intakequestion_changelist")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:core_intakequestion_add")).status_code, 200)
        self.assertGreaterEqual(IntakeQuestion.objects.count(), 5)

    def test_limited_user_cannot_open_setup(self):
        self.limited_user("view_job")
        self.assertEqual(self.client.get(reverse("admin:core_intakequestion_changelist")).status_code, 403)
