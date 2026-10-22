"""Tests: off-site copies of backups in the R2 bucket (r182)."""
# ruff: noqa
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .. import backup as bk, offsite


class FakeObject:
    def __init__(self, bucket, key):
        self.bucket, self.key = bucket, key

    @property
    def size(self):
        return len(self.bucket.data[self.key])

    def delete(self):
        self.bucket.data.pop(self.key, None)


class FakeBucket:
    """Stands in for the boto3 bucket: a dict of key -> bytes."""
    def __init__(self):
        self.data, self.fail = {}, False

    def upload_file(self, path, key):
        if self.fail:
            raise OSError("InvalidAccessKeyId: the keys are wrong")
        self.data[key] = Path(path).read_bytes()

    def Object(self, key):
        return FakeObject(self, key)

    @property
    def objects(self):
        outer = self

        class Q:
            def filter(self, Prefix=""):
                return [FakeObject(outer, k) for k in sorted(outer.data) if k.startswith(Prefix)]
        return Q()


class Base(TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()
        self.ov = override_settings(BACKUP_DIR=self.tmp, BACKUP_EXTRA_DIR="")
        self.ov.enable()
        self.addCleanup(self.ov.disable)
        self.bucket = FakeBucket()
        for target, val in (("core.offsite.active", lambda: True), ("core.offsite._bucket", lambda: self.bucket)):
            p = mock.patch(target, val)
            p.start()
            self.addCleanup(p.stop)
        import shutil
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def make(self, when=None):
        return bk.make_backup(now=when or datetime.now(), prune=False)


class UploadTests(Base):
    def test_a_new_backup_is_copied_to_the_bucket(self):
        r = self.make()
        self.assertEqual(r.warnings, [])
        self.assertEqual(list(self.bucket.data), [offsite.PREFIX + r.path.name])
        self.assertEqual(self.bucket.data[offsite.PREFIX + r.path.name], r.path.read_bytes())

    def test_a_bucket_problem_is_a_warning_not_a_failed_backup(self):
        self.bucket.fail = True
        r = self.make()
        self.assertTrue(r.path.exists())
        self.assertIn("copy to the cloud bucket failed", r.warnings[0])
        self.assertIn("keys", r.warnings[0].lower())

    def test_nothing_happens_when_the_bucket_is_off(self):
        with mock.patch("core.offsite.active", lambda: False):
            r = self.make()
        self.assertEqual((r.warnings, self.bucket.data), ([], {}))

    def test_listing_only_shows_backup_zips(self):
        r = self.make()
        self.bucket.data["_backups/notes.txt"] = b"x"
        self.bucket.data["photos/a.jpg"] = b"x"
        self.assertEqual([b["name"] for b in offsite.remote_backups()], [r.path.name])


class SyncTests(Base):
    def test_sync_catches_up_and_is_repeatable(self):
        now = datetime.now()
        with mock.patch("core.offsite.active", lambda: False):
            a = self.make(now - timedelta(days=2))
            b = self.make(now - timedelta(days=1))
        r = offsite.sync(now)
        self.assertEqual((r["copied"], r["failed"]), (2, []))
        self.assertEqual(offsite.sync(now)["copied"], 0)
        self.assertEqual(len(self.bucket.data), 2)

    def test_sync_reports_failures(self):
        with mock.patch("core.offsite.active", lambda: False):
            self.make()
        self.bucket.fail = True
        r = offsite.sync()
        self.assertEqual(r["copied"], 0)
        self.assertEqual(len(r["failed"]), 1)


class PruneTests(Base):
    def test_old_copies_are_thinned_like_the_disk(self):
        now = datetime(2026, 10, 22, 12, 0, 0)
        names = []
        for days in (1, 2, 20, 21, 22, 23):          # the three-week-old ones fall in the same ISO week or neighbouring ones
            r = self.make(now - timedelta(days=days))
            names.append(r.path.name)
        removed = bk.prune_old(now)
        self.assertTrue(removed)
        for n in removed:
            self.assertNotIn(offsite.PREFIX + n, self.bucket.data)
        for n in set(names) - set(removed):
            self.assertIn(offsite.PREFIX + n, self.bucket.data)

    def test_the_newest_copy_is_never_removed(self):
        now = datetime.now()
        r = self.make(now)
        self.assertEqual(offsite.prune(now), [])
        self.assertIn(offsite.PREFIX + r.path.name, self.bucket.data)


class SummaryAndPageTests(Base):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("offboss", "o@x.com", "pw")
        self.client.force_login(self.boss)

    def test_summary_fresh_and_stale(self):
        self.assertTrue(offsite.summary()["stale"])           # nothing there yet
        self.make()
        s = offsite.summary()
        self.assertEqual((s["on"], s["count"], s["stale"]), (True, 1, False))
        self.bucket.data.clear()
        self.make(datetime.now() - timedelta(hours=60))
        self.assertTrue(offsite.summary()["stale"])

    def test_summary_when_off_or_broken(self):
        with mock.patch("core.offsite.active", lambda: False):
            self.assertFalse(offsite.summary()["on"])
        with mock.patch("core.offsite.remote_backups", side_effect=OSError("AccessDenied")):
            self.assertTrue(offsite.summary()["error"])

    def test_page_card_and_button(self):
        self.make()
        r = self.client.get(reverse("backups"))
        self.assertContains(r, "Off-site copies")
        self.assertContains(r, "Each backup is copied to your private bucket")
        self.assertContains(r, "Copy backups to the bucket now")

    def test_page_warns_when_off(self):
        with mock.patch("core.offsite.active", lambda: False):
            r = self.client.get(reverse("backups"))
        self.assertContains(r, "only on the server")

    def test_button_syncs(self):
        with mock.patch("core.offsite.active", lambda: False):
            self.make()
        with mock.patch("core.cloud.active", lambda: True):
            r = self.client.post(reverse("cloud_action", args=["offsite"]), follow=True)
        self.assertContains(r, "Copied 1 backup")
        self.assertEqual(len(self.bucket.data), 1)

    def test_only_the_owner_can_press_it(self):
        u = get_user_model().objects.create_user("plainoff", "p@x.com", "pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.post(reverse("cloud_action", args=["offsite"])).status_code, 403)
