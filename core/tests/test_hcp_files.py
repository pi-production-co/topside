"""Tests: copying Housecall Pro job attachments onto Topside jobs (core/hcp_files.py)."""
# ruff: noqa
import io
import os
import shutil
import tempfile
import urllib.error
from datetime import timedelta
from unittest import mock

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


def row(number, atts=(), api_id=None):
    return {"id": api_id or f"job_{number}", "invoice_number": number, "attachments": list(atts)}


def att(i, name, url, ftype="image/jpeg"):
    return {"id": i, "file_name": name, "url": url, "file_type": ftype}


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        self.ov = override_settings(MEDIA_ROOT=self.media, HCP_FILES_ALLOW_DISK=True, HCP_IMPORT_SYNC=True, HCP_FILES_PAUSE=0)
        self.ov.enable()
        self.env = mock.patch.dict(os.environ, {"HCP_API_KEY": "test-key"})
        self.env.start()
        self.today = timezone.localdate()
        self.open_job = self.job("scheduled", hcp_id="18-1")                          # Topside keeps the export's "Job #" as the Housecall Pro ID
        self.done_job = self.job("paid", name="Lee Done", address="3 Elm", hcp_id="22", completed_at=self.today - timedelta(days=100))
        self.old_job = self.job("paid", name="Old Timer", address="9 Pine", hcp_id="7", completed_at=self.today - timedelta(days=365 * 3))
        self.no_id = self.job("scheduled", name="Never Imported", address="5 Ash")

    def tearDown(self):
        self.env.stop()
        self.ov.disable()
        shutil.rmtree(self.media, ignore_errors=True)
        super().tearDown()

    def api(self, rows, per_page=100, fresh=None):
        """A stand-in for the Housecall Pro API: the job list in pages, and one job by its API id (for a fresh file link)."""
        calls = []

        def fake(path):
            calls.append(path)
            if path.startswith("/jobs?"):
                n = int(path.split("page=")[1].split("&")[0])
                pages = max(1, -(-len(rows) // per_page))
                return {"page": n, "total_pages": pages, "jobs": rows[(n - 1) * per_page:n * per_page]}
            return {"attachments": fresh or []}
        fake.calls = calls
        return fake

    def run_all(self, rows, files, years=2, dry=False, **kw):
        imp = hf.create(self.boss, years, dry)
        with mock.patch.object(hf, "api_get", self.api(rows, **kw)), mock.patch.object(hf, "download", lambda url: files[url]):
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

    def test_a_housecall_pro_job_is_matched_by_its_number(self):
        other = self.job("scheduled", name="Dup One", address="1 A", hcp_id="50~20240101")
        self.job("scheduled", name="Dup Two", address="2 B", hcp_id="50~20240202")
        single = self.job("scheduled", name="Solo", address="3 C", hcp_id="61~20240105")
        m = hf.Matcher(hf.eligible_jobs(2)[0])
        self.assertEqual(m.find("18-1"), (self.open_job.pk, ""))          # the exact ID
        self.assertEqual(m.find("61"), (single.pk, ""))                    # the number before a "~", when only one job has it
        self.assertEqual(m.find("50"), (None, "ambiguous"))                # two jobs share it: not guessed
        self.assertEqual(m.find("50~20240101"), (other.pk, ""))
        self.assertEqual(m.find("999"), (None, ""))
        self.assertEqual(m.find(""), (None, ""))
        self.assertEqual((hf.shape("18-1"), hf.shape("J00042")), ("99-9", "A99999"))


class Copying(Base):
    def rows(self):
        return [row("18-1", [att("a1", "roof front.jpg", "u1"), att("a2", "Signed Contract.pdf", "u2", "application/pdf"), att("a3", "drone.mp4", "u3", "video/mp4")]),
                row("22", [att("b1", "after.jpg", "u4")]),
                row("9999", [att("c1", "not ours.jpg", "u5")])]                  # a Housecall Pro job that is not in Topside

    def files(self):
        return {"u1": jpeg(), "u2": b"%PDF-1.4 test", "u3": b"video", "u4": jpeg((10, 10)), "u5": jpeg()}

    def test_pictures_and_documents_land_on_the_matching_jobs_and_videos_are_skipped(self):
        imp = self.run_all(self.rows(), self.files())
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
        self.assertFalse(JobFile.objects.filter(hcp_attachment_id="c1").exists())            # not a Topside job
        r = imp.result
        self.assertEqual((r["saved"], r["videos_skipped"], r["jobs_with_files"], r["files_seen"], r["jobs_matched"], r["hcp_jobs_read"]), (3, 1, 2, 4, 2, 3))
        self.assertGreater(r["saved_bytes"], 0)

    def test_running_it_again_copies_nothing_twice(self):
        self.run_all(self.rows(), self.files())
        imp = self.run_all(self.rows(), self.files())
        self.assertEqual(JobFile.objects.exclude(hcp_attachment_id="").count(), 3)
        self.assertEqual((imp.result.get("saved", 0), imp.result["already_here"]), (0, 3))

    def test_a_count_only_run_saves_nothing_and_does_not_download(self):
        imp = hf.create(self.boss, 2, True)
        boom = mock.Mock(side_effect=AssertionError("must not download"))
        with mock.patch.object(hf, "api_get", self.api(self.rows())), mock.patch.object(hf, "download", boom):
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
        with mock.patch.object(hf, "api_get", self.api(self.rows())), mock.patch.object(hf, "download", files):
            hf.start(imp.pk)
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.result["failed"], imp.result["too_big"], imp.result["saved"]), ("done", 1, 1, 1))

    def test_a_link_that_has_expired_is_asked_for_again_once(self):
        seen = []

        def files(url):
            seen.append(url)
            if url == "old":
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
            return jpeg()
        imp = hf.create(self.boss, 2, False)
        api = self.api([row("18-1", [att("a1", "x.jpg", "old")], api_id="job_abc")], fresh=[att("a1", "x.jpg", "new")])
        with mock.patch.object(hf, "api_get", api), mock.patch.object(hf, "download", files):
            hf.start(imp.pk)
        imp.refresh_from_db()
        self.assertEqual((imp.result["saved"], seen), (1, ["old", "new"]))
        self.assertIn("/jobs/job_abc?expand[]=attachments", api.calls)

    def test_a_picture_that_cannot_be_read_is_kept_as_it_came(self):
        imp = self.run_all([row("18-1", [att("z", "odd.jpg", "uz")])], {"uz": b"not really a picture"})
        jf = JobFile.objects.get(hcp_attachment_id="z")
        self.assertEqual(jf.kind, "other")
        self.assertEqual(imp.result["saved"], 1)

    def test_a_number_shared_by_several_jobs_here_is_counted_not_guessed(self):
        self.job("scheduled", name="Dup One", address="1 A", hcp_id="50~20240101")
        self.job("scheduled", name="Dup Two", address="2 B", hcp_id="50~20240202")
        imp = self.run_all([row("50", [att("d1", "d.jpg", "ud")])], {"ud": jpeg()})
        self.assertEqual((imp.result["ambiguous"], imp.result.get("saved", 0)), (1, 0))

    def test_the_list_is_read_page_by_page_and_continue_resumes_after_a_problem(self):
        rows = [row("18-1", [att("a1", "a.jpg", "u1")]), row("22", [att("b1", "b.jpg", "u4")]), row("7", [])]
        files = {"u1": jpeg(), "u4": jpeg()}
        real = self.api(rows, per_page=1)

        def flaky(path):
            if "page=2" in path and not getattr(flaky, "healed", False):
                raise hf.HcpFilesError("Housecall Pro refused the API key (check HCP_API_KEY).")
            return real(path)
        imp = hf.create(self.boss, 2, False)
        with mock.patch.object(hf, "api_get", flaky), mock.patch.object(hf, "download", lambda u: files[u]):
            hf.start(imp.pk)
            imp.refresh_from_db()
            self.assertEqual((imp.status, imp.done_pages, imp.total_pages), ("failed", 1, 3))
            self.assertIn("refused the API key", imp.message)
            flaky.healed = True
            self.assertEqual(hf.start(imp.pk), "")
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.done_pages, imp.result["saved"]), ("done", 3, 2))
        self.assertEqual([p for p in real.calls if p.startswith("/jobs?")].count("/jobs?page=1&page_size=100&expand[]=attachments"), 1)   # page 1 was not read again

    def test_a_stopped_run_stops_and_does_not_read_more_pages(self):
        imp = hf.create(self.boss, 2, True)
        rows = [row("18-1"), row("22"), row("7")]
        real = self.api(rows, per_page=1)

        def api(path):
            out = real(path)
            hf.stop(imp.pk)                                              # pressed Stop while the first page was being read
            return out
        with mock.patch.object(hf, "api_get", api):
            hf.start(imp.pk)
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.done_pages), ("stopped", 1))


class Guards(Base):
    def test_it_will_not_start_without_the_key_or_without_cloud_storage(self):
        imp = hf.create(self.boss, 2, False)
        with mock.patch.dict(os.environ, {"HCP_API_KEY": ""}):
            self.assertIn("HCP_API_KEY", hf.start(imp.pk))
        with override_settings(HCP_FILES_ALLOW_DISK=False, USE_R2=False):
            self.assertIn("R2", hf.start(imp.pk))
            counting = hf.create(self.boss, 2, True)                   # counting saves nothing, so it is allowed
            with mock.patch.object(hf, "api_get", self.api([])):
                self.assertEqual(hf.start(counting.pk), "")

    def test_only_the_owner_sees_the_page_and_it_explains_a_missing_key(self):
        self.assertContains(self.client.get(reverse("hcp_files")), "Import files from Housecall Pro")
        with mock.patch.dict(os.environ, {"HCP_API_KEY": ""}):
            self.assertContains(self.client.get(reverse("hcp_files")), 'id="hf-nokey"')
        self.limited_user("view_job")
        self.assertEqual(self.client.get(reverse("hcp_files")).status_code, 403)

    def test_the_page_starts_a_count_and_lists_the_run(self):
        with mock.patch.object(hf, "api_get", self.api([row("18-1", [att("a1", "x.jpg", "u")])])):
            r = self.client.post(reverse("hcp_files"), {"action": "begin", "years": "2", "dry": "1"}, follow=True)
        self.assertContains(r, 'id="hf-runs"')
        self.assertContains(r, "count only")
        self.assertContains(r, "1 Housecall Pro jobs read")
        self.assertEqual(HcpFileImport.objects.get().result["would_save"], 1)

    def test_when_nothing_matches_the_page_shows_how_the_two_numbering_styles_look(self):
        with mock.patch.object(hf, "api_get", self.api([row("12345", [att("a1", "x.jpg", "u")])])):
            r = self.client.post(reverse("hcp_files"), {"action": "begin", "years": "2", "dry": "1"}, follow=True)
        self.assertContains(r, "None matched")
        self.assertContains(r, "99999")                                  # Housecall Pro's style
        self.assertContains(r, "99-9")                                   # Topside's style

    def test_the_import_page_links_to_it(self):
        self.assertContains(self.client.get(reverse("hcp_import")), reverse("hcp_files"))


class Trial(Base):
    def rows(self):
        return [row("18-1", [att("a1", "a.jpg", "u1")]), row("22", [att("b1", "b.jpg", "u2")]), row("7", [att("c1", "c.jpg", "u3")])]

    def test_a_trial_stops_after_the_first_jobs_with_files_and_a_full_run_then_does_the_rest(self):
        self.old_job.hcp_id = "7"                                       # (a finished job older than two years: only picked up with a longer look-back)
        files = {"u1": jpeg(), "u2": jpeg(), "u3": jpeg()}
        trial = hf.create(self.boss, 4, False, 2)
        with mock.patch.object(hf, "api_get", self.api(self.rows())), mock.patch.object(hf, "download", lambda u: files[u]):
            self.assertEqual(hf.start(trial.pk), "")
        trial.refresh_from_db()
        self.assertEqual((trial.status, trial.result["jobs_with_files"], trial.result["saved"]), ("done", 2, 2))
        self.assertIn("Trial finished", trial.message)
        self.assertEqual(JobFile.objects.exclude(hcp_attachment_id="").count(), 2)
        full = hf.create(self.boss, 4, False)
        with mock.patch.object(hf, "api_get", self.api(self.rows())), mock.patch.object(hf, "download", lambda u: files[u]):
            hf.start(full.pk)
        full.refresh_from_db()
        self.assertEqual((full.result["saved"], full.result["already_here"]), (1, 2))      # only the one the trial left; nothing twice
        self.assertEqual(JobFile.objects.exclude(hcp_attachment_id="").count(), 3)

    def test_the_page_takes_a_trial_size(self):
        with mock.patch.object(hf, "api_get", self.api(self.rows())), mock.patch.object(hf, "download", lambda u: jpeg()):
            r = self.client.post(reverse("hcp_files"), {"action": "begin", "years": "2", "max_jobs": "1"}, follow=True)
        self.assertContains(r, "trial of 1")
        self.assertEqual(HcpFileImport.objects.get().result["jobs_with_files"], 1)


class Memory(Base):
    def test_a_huge_picture_that_cannot_be_decoded_cheaply_is_kept_as_it_came(self):
        from PIL import Image
        out = io.BytesIO()
        Image.new("RGB", (40, 30), (1, 2, 3)).save(out, "PNG")
        with mock.patch.object(hf, "BIG_PICTURE_PIXELS", 100):          # pretend 1,200 pixels is "huge"
            imp = self.run_all([row("18-1", [att("p1", "plan.png", "up", "image/png")])], {"up": out.getvalue()})
        jf = JobFile.objects.get(hcp_attachment_id="p1")
        self.assertEqual((jf.kind, imp.result["saved"], bool(jf.thumb)), ("other", 1, False))
        with jf.file.open("rb") as fh:
            self.assertEqual(fh.read(), out.getvalue())                  # the original bytes, untouched

    def test_a_big_jpeg_is_still_shrunk(self):
        with mock.patch.object(hf, "BIG_PICTURE_PIXELS", 100):
            self.run_all([row("18-1", [att("j1", "big.jpg", "uj")])], {"uj": jpeg((200, 100))})
        self.assertEqual(JobFile.objects.get(hcp_attachment_id="j1").kind, "photo")


class Parallel(Base):
    def test_several_files_at_once_still_land_correctly_and_only_the_main_thread_writes_to_the_database(self):
        atts = [att(f"p{i}", f"photo {i}.jpg", f"u{i}") for i in range(12)]
        files = {f"u{i}": jpeg((20 + i, 10)) for i in range(12)}
        with mock.patch.dict(os.environ, {"HCP_FILES_WORKERS": "4"}):
            imp = self.run_all([row("18-1", atts)], files)
        self.assertEqual((imp.status, imp.result["saved"]), ("done", 12))
        self.assertEqual(set(JobFile.objects.filter(job=self.open_job).values_list("hcp_attachment_id", flat=True)), {f"p{i}" for i in range(12)})
        self.assertTrue(all(f.thumb.name for f in JobFile.objects.filter(job=self.open_job)))

    def test_the_same_file_listed_twice_is_copied_once(self):
        imp = self.run_all([row("18-1", [att("d1", "a.jpg", "u"), att("d1", "a.jpg", "u")])], {"u": jpeg()})
        self.assertEqual((imp.result["saved"], JobFile.objects.filter(hcp_attachment_id="d1").count()), (1, 1))

    def test_progress_is_recorded_after_every_job_so_a_long_page_never_looks_dead(self):
        self.job("scheduled", name="Third", address="8 Fir", hcp_id="31")
        rows = [row("18-1", [att("a", "a.jpg", "ua")]), row("22", [att("b", "b.jpg", "ub")]), row("31", [att("c", "c.jpg", "uc")])]
        imp = hf.create(self.boss, 2, False)
        with mock.patch.object(hf, "api_get", self.api(rows)), mock.patch.object(hf, "download", lambda u: jpeg()):
            with mock.patch.object(hf, "timezone", wraps=timezone) as tz:
                hf.start(imp.pk)
                beats = tz.now.call_count
        imp.refresh_from_db()
        self.assertEqual(imp.result["saved"], 3)
        self.assertGreaterEqual(beats, 4)                                # one beat per job (three) plus the page

    def test_stop_pressed_inside_a_page_stops_between_jobs_and_continue_finishes_without_doubling(self):
        self.job("scheduled", name="Third", address="8 Fir", hcp_id="31")
        rows = [row("18-1", [att("a", "a.jpg", "ua")]), row("22", [att("b", "b.jpg", "ub")]), row("31", [att("c", "c.jpg", "uc")])]
        imp = hf.create(self.boss, 2, False)
        calls = []

        class Gc:                                                        # called once per finished job, in the main thread
            @staticmethod
            def collect():
                calls.append(1)
                if len(calls) == 1:
                    hf.stop(imp.pk)                                      # Stop pressed just after the first job's file was copied
        with mock.patch.object(hf, "api_get", self.api(rows)), mock.patch.object(hf, "download", lambda u: jpeg()), mock.patch.object(hf, "gc", Gc):
            hf.start(imp.pk)
            imp.refresh_from_db()
            self.assertEqual((imp.status, imp.done_pages, JobFile.objects.exclude(hcp_attachment_id="").count()), ("stopped", 0, 1))      # the page is not marked done
            self.assertEqual(hf.start(imp.pk), "")
        imp.refresh_from_db()
        self.assertEqual((imp.status, JobFile.objects.exclude(hcp_attachment_id="").count()), ("done", 3))
