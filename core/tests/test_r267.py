"""Tests: job documents with drag and drop (core/job_docs.py) and the photos page drop hook."""
# ruff: noqa
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from ..models import JobFile
from .common import DashboardBase

TMP = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=TMP)
class DocTests(DashboardBase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.j = self.job("estimate", "Doc roof", "5 Oak St")
        self.url = reverse("job_file_upload", args=[self.j.pk])

    def up(self, name="Signed contract.pdf", data=b"%PDF-1.4 x", **kw):
        return self.client.post(self.url, {"file": SimpleUploadedFile(name, data), **kw})

    def test_upload_guesses_kind_and_lists(self):
        r = self.up()
        self.assertEqual(r.status_code, 200)
        f = JobFile.objects.get(job=self.j)
        self.assertEqual(f.kind, "contract")
        self.assertEqual(f.caption, "Signed contract.pdf")
        self.assertContains(self.client.get(reverse("job_overview", args=[self.j.pk])), "Signed contract.pdf")
        self.assertContains(self.client.get(reverse("job_overview", args=[self.j.pk])), "Drop files here")

    def test_chosen_kind_wins(self):
        self.up("scan.pdf", kind="permit")
        self.assertEqual(JobFile.objects.get().kind, "permit")

    def test_refuses_scripts_empty_and_big(self):
        for name in ("evil.html", "x.svg", "run.exe", "noext"):
            self.assertEqual(self.up(name).status_code, 400, name)
        self.assertEqual(self.up("a.pdf", b"").status_code, 400)
        with self.settings():
            from .. import job_docs
            old = job_docs.MAX_BYTES
            job_docs.MAX_BYTES = 5
            try:
                self.assertEqual(self.up("a.pdf", b"123456").status_code, 400)
            finally:
                job_docs.MAX_BYTES = old
        self.assertEqual(JobFile.objects.count(), 0)

    def test_photos_not_listed_as_files(self):
        JobFile.objects.create(job=self.j, kind="photo", file="job_files/x.jpg")
        self.up()
        page = self.client.get(reverse("job_overview", args=[self.j.pk])).content.decode()
        self.assertIn("Files <small", page)
        self.assertIn("(1)", page.split("Files <small")[1][:40])

    def test_delete_and_permissions(self):
        self.up()
        f = JobFile.objects.get()
        self.limited_user("view_jobfile", "view_job")
        self.assertEqual(self.up("b.pdf").status_code, 403)
        self.assertEqual(self.client.post(reverse("job_file_delete", args=[f.pk])).status_code, 403)
        self.assertNotContains(self.client.get(reverse("job_overview", args=[self.j.pk])), "Drop files here")
        self.client.force_login(self.boss)
        self.assertEqual(self.client.post(reverse("job_file_delete", args=[f.pk])).status_code, 200)
        self.assertEqual(JobFile.objects.count(), 0)

    def test_no_view_no_files_card(self):
        self.up()
        self.limited_user("view_job")
        self.assertNotContains(self.client.get(reverse("job_overview", args=[self.j.pk])), 'id="jo-files"')

    def test_photos_page_has_drop_hook(self):
        self.assertContains(self.client.get(reverse("job_photos", args=[self.j.pk])), "drag and drop (r267)")

    def test_photo_and_video_delete_confirms_announce_through_the_toast(self):
        r = self.client.get(reverse("job_photos", args=[self.j.pk]))
        self.assertContains(r, "Tap the button again within 4 seconds to delete this photo.")
        self.assertContains(r, "Tap the button again within 4 seconds to delete this video.")
