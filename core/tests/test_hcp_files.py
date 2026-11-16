"""Tests: copying Housecall Pro job attachments onto Topside jobs (core/hcp_files.py)."""
# ruff: noqa
import io
import os
import shutil
import tempfile
from datetime import timedelta
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import hcp_files as hf
from ..models import HcpFileImport, JobFile
from .common import DashboardBase


def jpeg(size=(40, 30)):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(out, "JPEG")
    return out.getvalue()


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        self.ov = override_settings(MEDIA_ROOT=self.media, HCP_FILES_ALLOW_DISK=True, HCP_IMPORT_SYNC=True, HCP_FILES_PAUSE=0)
        self.ov.enable()
        self.env = mock.patch.dict(os.environ, {"HCP_API_KEY": "test-key"})
        self.env.start()
        self.today = timezone.localdate()
        self.open_job = self.job("scheduled", hcp_id="J-OPEN")
        self.done_job = self.job("paid", name="Lee Done", address="3 Elm", hcp_id="J-DONE", completed_at=self.today - timedelta(days=100))
        self.old_job = self.job("paid", name="Old Timer", address="9 Pine", hcp_id="J-OLD", completed_at=self.today - timedelta(days=365 * 3))
        self.no_id = self.job("scheduled", name="Never Imported", address="5 Ash")

    def tearDown(self):
        self.env.stop()
        self.ov.disable()
        shutil.rmtree(self.media, ignore_errors=True)
        super().tearDown()

    def api(self, by_job):
        """A stand-in for the Housecall Pro API: {housecall job id: [attachments]}."""
        calls = []

        def fake(path):
            calls.append(path)
            hid = path.split("/jobs/")[1].split("?")[0]
            return {"id": hid, "attachments": by_job.get(hid, [])}
        fake.calls = calls
        return fake

    def run_all(self, by_job, files, years=2, dry=False):
        imp = hf.create(self.boss, years, dry)
        with mock.patch.object(hf, "api_get", self.api(by_job)), mock.patch.object(hf, "download", lambda url: files[url]):
            self.assertEqual(hf.start(imp.pk), "")
        return HcpFileImport.objects.get(pk=imp.pk)


class Which(Base):
    def test_open_jobs_and_recent_finished_jobs_only_and_only_jobs_that_have_a_housecall_pro_id(self):
        ids, n_open, n_done = hf.eligible_jobs(2)
        self.assertEqual(set(ids), {self.open_job.pk, self.done_job.pk})
        self.assertEqual((n_open, n_done), (1, 1))
        self.assertEqual(ids[0], self.open_job.pk)                      # open ones first
        self.assertIn(self.old_job.pk, hf.eligible_jobs(4)[0])           # a longer look-back brings the old one

    def test_files_are_told_apart_by_name_and_type(self):
        self.assertEqual([hf.classify(n) for n in ("a.JPG", "b.png", "c.mp4", "d.pdf", "e.heic", "f.MOV")], ["photo", "photo", "video", "other", "other", "video"])
        self.assertEqual(hf.classify("noext", "image/jpeg"), "photo")
        self.assertEqual(hf.classify("noext", "video/quicktime"), "video")
        self.assertEqual([hf.kind_for(n) for n in ("Signed Contract.pdf", "City permit.pdf", "Receipt 4.pdf", "misc.pdf")], ["contract", "permit", "receipt", "other"])


class Copying(Base):
    def atts(self):
        return {"J-OPEN": [{"id": "a1", "file_name": "roof front.jpg", "url": "u1", "file_type": "image/jpeg"},
                           {"id": "a2", "file_name": "Signed Contract.pdf", "url": "u2", "file_type": "application/pdf"},
                           {"id": "a3", "file_name": "drone.mp4", "url": "u3", "file_type": "video/mp4"}],
                "J-DONE": [{"id": "b1", "file_name": "after.jpg", "url": "u4", "file_type": "image/jpeg"}]}

    def files(self):
        return {"u1": jpeg(), "u2": b"%PDF-1.4 test", "u3": b"video", "u4": jpeg((10, 10))}

    def test_pictures_and_documents_land_on_the_matching_jobs_and_videos_are_skipped(self):
        imp = self.run_all(self.atts(), self.files())
        self.assertEqual(imp.status, "done")
        photo = JobFile.objects.get(job=self.open_job, hcp_attachment_id="a1")
        self.assertEqual((photo.kind, photo.caption), ("photo", "roof front.jpg"))
        self.assertTrue(photo.thumb.name)                                # shrunk and given a thumbnail like any photo
        doc = JobFile.objects.get(job=self.open_job, hcp_attachment_id="a2")
        self.assertEqual(doc.kind, "contract")
        with doc.file.open("rb") as fh:
            self.assertEqual(fh.read(), b"%PDF-1.4 test")
        self.assertFalse(JobFile.objects.filter(hcp_attachment_id="a3").exists())
        self.assertTrue(JobFile.objects.filter(job=self.done_job, hcp_attachment_id="b1").exists())
        r = imp.result
        self.assertEqual((r["saved"], r["videos_skipped"], r["jobs_with_files"], r["files_seen"]), (3, 1, 2, 4))
        self.assertGreater(r["saved_bytes"], 0)

    def test_running_it_again_copies_nothing_twice(self):
        self.run_all(self.atts(), self.files())
        imp = self.run_all(self.atts(), self.files())
        self.assertEqual(JobFile.objects.exclude(hcp_attachment_id="").count(), 3)
        self.assertEqual((imp.result.get("saved", 0), imp.result["already_here"]), (0, 3))

    def test_a_count_only_run_saves_nothing_and_does_not_download(self):
        imp = hf.create(self.boss, 2, True)
        boom = mock.Mock(side_effect=AssertionError("must not download"))
        with mock.patch.object(hf, "api_get", self.api(self.atts())), mock.patch.object(hf, "download", boom):
            hf.start(imp.pk)
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.result["would_save"], imp.result["videos_skipped"]), ("done", 3, 1))
        self.assertFalse(JobFile.objects.exists())

    def test_one_file_that_will_not_download_or_is_too_big_does_not_stop_the_rest(self):
        def files(url):
            if url == "u1":
                raise OSError("network")
            if url == "u2":
                raise hf.TooBig
            return jpeg()
        imp = hf.create(self.boss, 2, False)
        with mock.patch.object(hf, "api_get", self.api(self.atts())), mock.patch.object(hf, "download", files):
            hf.start(imp.pk)
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.result["failed"], imp.result["too_big"], imp.result["saved"]), ("done", 1, 1, 1))

    def test_a_picture_that_cannot_be_read_is_kept_as_it_came(self):
        imp = self.run_all({"J-OPEN": [{"id": "z", "file_name": "odd.jpg", "url": "uz", "file_type": "image/jpeg"}]}, {"uz": b"not really a picture"})
        jf = JobFile.objects.get(hcp_attachment_id="z")
        self.assertEqual(jf.kind, "other")
        self.assertEqual(imp.result["saved"], 1)

    def test_a_job_housecall_pro_will_not_give_up_is_counted_and_the_run_goes_on(self):
        def api(path):
            if "J-OPEN" in path:
                raise OSError("timeout")
            return {"attachments": []}
        imp = hf.create(self.boss, 2, True)
        with mock.patch.object(hf, "api_get", api):
            hf.start(imp.pk)
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.result["jobs_failed"], imp.done_jobs), ("done", 1, 2))

    def test_a_refused_key_stops_the_run_with_a_message_and_continue_picks_up_there(self):
        calls = {"n": 0}

        def api(path):
            calls["n"] += 1
            if calls["n"] == 2:
                raise hf.HcpFilesError("Housecall Pro refused the API key (check HCP_API_KEY).")
            return {"attachments": []}
        imp = hf.create(self.boss, 2, True)
        with mock.patch.object(hf, "api_get", api):
            hf.start(imp.pk)
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.done_jobs), ("failed", 1))
        self.assertIn("refused the API key", imp.message)
        with mock.patch.object(hf, "api_get", self.api({})):
            self.assertEqual(hf.start(imp.pk), "")
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.done_jobs), ("done", 2))

    def test_a_stopped_run_stops_and_does_not_look_at_more_jobs(self):
        imp = hf.create(self.boss, 2, True)
        seen = []

        def api(path):
            seen.append(path)
            hf.stop(imp.pk)                                              # pressed Stop while the first job was being read
            return {"attachments": []}
        with mock.patch.object(hf, "api_get", api):
            hf.start(imp.pk)
        imp.refresh_from_db()
        self.assertEqual((imp.status, len(seen)), ("stopped", 1))


class Guards(Base):
    def test_it_will_not_start_without_the_key_or_without_cloud_storage(self):
        imp = hf.create(self.boss, 2, False)
        with mock.patch.dict(os.environ, {"HCP_API_KEY": ""}):
            self.assertIn("HCP_API_KEY", hf.start(imp.pk))
        with override_settings(HCP_FILES_ALLOW_DISK=False, USE_R2=False):
            self.assertIn("R2", hf.start(imp.pk))
            counting = hf.create(self.boss, 2, True)                   # counting saves nothing, so it is allowed
            with mock.patch.object(hf, "api_get", self.api({})):
                self.assertEqual(hf.start(counting.pk), "")

    def test_only_the_owner_sees_the_page_and_it_explains_a_missing_key(self):
        self.assertContains(self.client.get(reverse("hcp_files")), "Import files from Housecall Pro")
        with mock.patch.dict(os.environ, {"HCP_API_KEY": ""}):
            self.assertContains(self.client.get(reverse("hcp_files")), 'id="hf-nokey"')
        self.limited_user("view_job")
        self.assertEqual(self.client.get(reverse("hcp_files")).status_code, 403)

    def test_the_page_starts_a_count_and_lists_the_run(self):
        with mock.patch.object(hf, "api_get", self.api({"J-OPEN": [{"id": "a1", "file_name": "x.jpg", "url": "u", "file_type": "image/jpeg"}]})):
            r = self.client.post(reverse("hcp_files"), {"action": "begin", "years": "2", "dry": "1"}, follow=True)
        self.assertContains(r, 'id="hf-runs"')
        self.assertContains(r, "count only")
        self.assertEqual(HcpFileImport.objects.get().result["would_save"], 1)

    def test_the_import_page_links_to_it(self):
        self.assertContains(self.client.get(reverse("hcp_import")), reverse("hcp_files"))
