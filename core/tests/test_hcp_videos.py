"""Tests: copying Housecall Pro videos onto Topside jobs (core/hcp_files.py, r339)."""
# ruff: noqa
import io
import urllib.error
from unittest import mock

from django.urls import reverse

from .. import hcp_files as hf, photos
from ..models import HcpFileImport, JobFile
from .test_hcp_files import Base, att, jpeg, row

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
MOV = b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 64
MB = 1024 * 1024


def fh(data):
    return io.BytesIO(data)


class Videos(Base):
    def rows(self):
        return [row("18-1", [att("p1", "front.jpg", "up1"), att("v1", "walk around.mp4", "uv1", "video/mp4"), att("v2", "ridge.mov", "uv2", "video/quicktime")]),
                row("22", [att("v3", "long drone.mp4", "uv3", "video/mp4")])]

    def go(self, videos=True, dry=False, mb=100, sizes=None, videos_data=None, rows=None, **kw):
        imp = hf.create(self.boss, 2, dry, 0, videos, mb)
        sizes = sizes or {}
        data = videos_data or {"uv1": MP4, "uv2": MOV, "uv3": MP4}

        def dv(url, cap):
            self.cap = cap
            v = data[url]
            if isinstance(v, Exception):
                raise v
            return fh(v)

        def vs(url):
            v = sizes.get(url)
            if isinstance(v, Exception):
                raise v
            return v

        self.dv_mock = mock.Mock(side_effect=dv)
        with mock.patch.object(hf, "api_get", self.api(rows or self.rows(), **kw)), mock.patch.object(hf, "download", lambda u: jpeg()), \
             mock.patch.object(hf, "download_video", self.dv_mock), mock.patch.object(hf, "video_size", vs):
            self.assertEqual(hf.start(imp.pk), "")
        return HcpFileImport.objects.get(pk=imp.pk)

    def test_without_the_option_videos_are_skipped_and_never_fetched(self):
        imp = self.go(videos=False)
        self.assertEqual(imp.result["videos_skipped"], 3)
        self.assertFalse(JobFile.objects.filter(kind="video").exists())
        self.dv_mock.assert_not_called()
        self.assertTrue(JobFile.objects.filter(hcp_attachment_id="p1").exists())            # the picture still came

    def test_a_count_only_run_adds_up_the_sizes_and_downloads_nothing(self):
        imp = self.go(dry=True, sizes={"uv1": 50 * MB, "uv2": 150 * MB, "uv3": None})
        r = imp.result
        self.assertEqual((r["videos_found"], r["videos_would_save"], r["videos_too_big"], r["videos_size_unknown"]), (3, 1, 1, 1))
        self.assertEqual((r["videos_bytes"], r["videos_over_bytes"]), (50 * MB, 150 * MB))
        self.dv_mock.assert_not_called()
        self.assertFalse(JobFile.objects.filter(kind="video").exists())

    def test_a_size_that_cannot_be_read_is_counted_not_fatal(self):
        imp = self.go(dry=True, sizes={"uv1": urllib.error.URLError("nope"), "uv2": 10 * MB, "uv3": 20 * MB})
        self.assertEqual((imp.status, imp.result["videos_size_unknown"], imp.result["videos_would_save"]), ("done", 1, 2))

    def test_a_real_run_copies_each_video_onto_its_job_as_a_video(self):
        imp = self.go()
        v = JobFile.objects.get(job=self.open_job, hcp_attachment_id="v1")
        self.assertEqual((v.kind, v.caption), ("video", "walk around.mp4"))
        self.assertFalse(v.thumb)
        with v.file.open("rb") as f:
            self.assertEqual(f.read(), MP4)
        self.assertTrue(v.file.name.endswith(".mp4"))
        self.assertTrue(JobFile.objects.get(hcp_attachment_id="v2").file.name.endswith(".mov"))
        self.assertTrue(JobFile.objects.filter(job=self.done_job, hcp_attachment_id="v3").exists())
        self.assertEqual((imp.result["videos_saved"], imp.result["videos_found"]), (3, 3))
        self.assertIn(v, list(photos.job_videos(self.open_job)))                              # it shows where videos show
        self.assertEqual(self.cap, 100 * MB)

    def test_running_it_again_copies_nothing_twice(self):
        self.go()
        imp = self.go()
        self.assertEqual(JobFile.objects.filter(kind="video").count(), 3)
        self.assertEqual(imp.result.get("videos_saved", 0), 0)
        self.assertGreaterEqual(imp.result["already_here"], 3)

    def test_a_video_that_was_skipped_earlier_comes_with_the_later_run(self):
        self.go(videos=False)
        self.assertFalse(JobFile.objects.filter(kind="video").exists())
        imp = self.go(videos=True)
        self.assertEqual(JobFile.objects.filter(kind="video").count(), 3)

    def test_the_size_limit_is_the_runs_choice(self):
        self.go(mb=250)
        self.assertEqual(self.cap, 250 * MB)

    def test_a_video_over_the_limit_is_skipped_and_counted_and_the_rest_carry_on(self):
        imp = self.go(videos_data={"uv1": hf.TooBig(), "uv2": MOV, "uv3": MP4})
        self.assertEqual((imp.result["videos_too_big"], imp.result["videos_saved"]), (1, 2))
        self.assertFalse(JobFile.objects.filter(hcp_attachment_id="v1").exists())

    def test_a_kind_the_app_cannot_play_is_not_stored(self):
        imp = self.go(videos_data={"uv1": b"RIFF....AVI LIST" + b"\x00" * 40, "uv2": MOV, "uv3": MP4})
        self.assertEqual((imp.result["videos_other_format"], imp.result["videos_saved"]), (1, 2))
        self.assertFalse(JobFile.objects.filter(hcp_attachment_id="v1").exists())

    def test_one_video_that_will_not_come_does_not_stop_the_run(self):
        imp = self.go(videos_data={"uv1": urllib.error.URLError("reset"), "uv2": MOV, "uv3": MP4})
        self.assertEqual((imp.status, imp.result["videos_failed"], imp.result["videos_saved"]), ("done", 1, 2))

    def test_an_expired_link_is_asked_for_again_once(self):
        calls = []

        def dv(url, cap):
            calls.append(url)
            if url == "uv1":
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
            return fh(MP4)
        imp = hf.create(self.boss, 2, False, 0, True, 100)
        fresh = [{"id": "v1", "url": "uv1-new"}, {"id": "v2", "url": "uv2"}, {"id": "v3", "url": "uv3"}]
        with mock.patch.object(hf, "api_get", self.api(self.rows(), fresh=fresh)), mock.patch.object(hf, "download", lambda u: jpeg()), mock.patch.object(hf, "download_video", dv):
            hf.start(imp.pk)
        self.assertIn("uv1-new", calls)
        self.assertTrue(JobFile.objects.filter(hcp_attachment_id="v1").exists())

    def test_the_run_remembers_it_was_a_video_run(self):
        imp = self.go(dry=True, sizes={"uv1": MB, "uv2": MB, "uv3": MB}, mb=500)
        self.assertEqual((imp.videos, imp.max_video_mb), (True, 500))


class Streaming(Base):
    def fake_response(self, chunks, headers=None):
        class R:
            def __init__(self):
                self.headers = headers or {}
                self._chunks = list(chunks)

            def read(self, n=-1):
                return self._chunks.pop(0) if self._chunks else b""

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return R()

    def test_a_download_is_streamed_to_a_file_and_rewound(self):
        with mock.patch("urllib.request.urlopen", return_value=self.fake_response([b"a" * 10, b"b" * 10])):
            f = hf.download_video("http://x", 100)
        self.assertEqual(f.read(), b"a" * 10 + b"b" * 10)
        f.close()

    def test_a_download_stops_past_the_limit_even_when_the_size_was_not_announced(self):
        with mock.patch("urllib.request.urlopen", return_value=self.fake_response([b"a" * 60, b"b" * 60])):
            with self.assertRaises(hf.TooBig):
                hf.download_video("http://x", 100)

    def test_an_announced_size_over_the_limit_is_refused_before_downloading(self):
        r = self.fake_response([b"never read"], {"Content-Length": "101"})
        with mock.patch("urllib.request.urlopen", return_value=r):
            with self.assertRaises(hf.TooBig):
                hf.download_video("http://x", 100)
        self.assertEqual(r._chunks, [b"never read"])

    def test_the_size_is_read_from_the_first_byte_request(self):
        r = self.fake_response([], {"Content-Range": "bytes 0-0/52428800", "Content-Length": "1"})
        with mock.patch("urllib.request.urlopen", return_value=r) as m:
            self.assertEqual(hf.video_size("http://x"), 52428800)
        self.assertEqual(m.call_args[0][0].get_header("Range"), "bytes=0-0")
        r2 = self.fake_response([], {"Content-Length": "777"})
        with mock.patch("urllib.request.urlopen", return_value=r2):
            self.assertEqual(hf.video_size("http://x"), 777)


class Page(Base):
    def test_the_page_offers_videos_and_a_run_remembers_the_choice(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("hcp_files")), 'name="videos"')
        with mock.patch.object(hf, "start", return_value=""):
            self.client.post(reverse("hcp_files"), {"action": "begin", "years": "2", "dry": "1", "videos": "1", "video_mb": "250"})
            imp = HcpFileImport.objects.latest("pk")
            self.assertEqual((imp.videos, imp.max_video_mb, imp.dry_run), (True, 250, True))
            self.client.post(reverse("hcp_files"), {"action": "begin", "years": "2", "video_mb": "9999"})
            imp = HcpFileImport.objects.latest("pk")
            self.assertEqual((imp.videos, imp.max_video_mb), (False, 100))                    # an odd size falls back to 100

    def test_the_results_show_the_video_numbers(self):
        imp = HcpFileImport.objects.create(created_by=self.boss, dry_run=True, videos=True, max_video_mb=100, status="done", total_pages=1, done_pages=1,
                                           result={"videos_found": 10, "videos_would_save": 8, "videos_bytes": 800 * MB, "videos_too_big": 2, "videos_over_bytes": 600 * MB})
        self.client.force_login(self.boss)
        r = self.client.get(reverse("hcp_files"))
        self.assertContains(r, "10 videos")
        self.assertContains(r, "800 MB in all")
        self.assertContains(r, "2 bigger (600 MB)")
