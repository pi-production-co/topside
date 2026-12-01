"""Tests: things that must hold when the live site runs two web workers (separate processes) (r383)."""
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from django.test import TestCase, override_settings

from core import backup, map_locations


class AutoBackupClaim(TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.settings_ = override_settings(BACKUP_DIR=Path(self.dir.name))
        self.settings_.enable()
        self.addCleanup(self.settings_.disable)

    def test_only_one_worker_claims_the_daily_backup(self):
        now = datetime.now()
        self.assertTrue(backup._claim_auto(now))
        self.assertFalse(backup._claim_auto(now))                      # the other worker: already being made
        backup._release_auto()
        self.assertTrue(backup._claim_auto(now))

    def test_a_claim_left_by_a_stopped_worker_expires(self):
        self.assertTrue(backup._claim_auto(datetime.now()))
        old = (datetime.now() - timedelta(hours=4)).timestamp()
        os.utime(Path(self.dir.name) / backup.AUTO_CLAIM, (old, old))
        self.assertTrue(backup._claim_auto(datetime.now()))

    @override_settings(CRM_AUTO_BACKUP=True)
    def test_a_backup_already_running_elsewhere_is_not_started_again(self):
        self.assertTrue(backup._claim_auto(datetime.now()))            # another worker is making one
        self.assertFalse(backup.auto_backup_if_due(background=False))
        self.assertEqual(backup.list_backups(), [])


class MapLocationsShared(TestCase):
    def tearDown(self):
        try:
            map_locations._path().unlink()
        except OSError:
            pass

    def test_progress_is_read_from_the_shared_file(self):
        map_locations._update(running=True, tried=3, found=2, missed=[9], total=10, beat=map_locations.timezone.now())
        s = map_locations.status()
        self.assertEqual((s["running"], s["tried"], s["found"], s["missed"]), (True, 3, 2, [9]))
        self.assertEqual(map_locations.start(), "It is already running.")   # the other worker refuses a second run

    def test_a_run_that_stopped_answering_does_not_look_busy_forever(self):
        map_locations._update(running=True, beat=map_locations.timezone.now() - timedelta(minutes=30))
        self.assertFalse(map_locations.is_running())

    def test_a_damaged_file_reads_as_not_running(self):
        map_locations._path().write_text("{not json", encoding="utf-8")
        self.assertFalse(map_locations.status()["running"])
