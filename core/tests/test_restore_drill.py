"""Tests: restore drills (core/backup.py drill_restore, core/restore_drill.py, the Backups page card, reminders, drill_worker and verify_backup)."""
# ruff: noqa
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone

from .. import backup, executive_summary, hubs, restore_drill as rd
from ..models import Employee, RestoreTest
from .common import DashboardBase


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        self.dir = tempfile.mkdtemp()
        self.ov = override_settings(BACKUP_DIR=Path(self.dir))
        self.ov.enable()
        self.addCleanup(self.ov.disable)
        self.addCleanup(shutil.rmtree, self.dir, True)

    def fake_backup(self, name="crm-backup-20261119-070000.zip", payload=b"{}"):
        p = Path(self.dir) / name
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("data.json", payload)
        return p

    def done(self, status="passed", days_ago=1, name="crm-backup-20261119-070000.zip"):
        t = timezone.now() - timedelta(days=days_ago)
        return RestoreTest.objects.create(backup_name=name, status=status, started_at=t, finished_at=t, records=100, kinds=10, seconds=40)


class Recording(Base):
    def test_a_passing_drill_is_recorded_with_its_numbers(self):
        self.fake_backup()
        with mock.patch.object(backup, "drill_restore", return_value={"records": 4321, "kinds": 55, "kind": "portable", "seconds": 61.2}):
            row = rd.start(sync=True)
        row.refresh_from_db()
        self.assertEqual((row.status, row.records, row.kinds, row.seconds), ("passed", 4321, 55, 61.2))
        self.assertIsNotNone(row.finished_at)
        self.assertIn("right number", row.message)

    def test_a_failing_drill_says_why(self):
        self.fake_backup()
        with mock.patch.object(backup, "drill_restore", side_effect=backup.BackupError("The numbers did not match. core.job: the backup has 5, the scratch copy has 4.")):
            row = rd.start(sync=True)
        row.refresh_from_db()
        self.assertEqual(row.status, "failed")
        self.assertIn("core.job", row.message)

    def test_an_unexpected_error_is_recorded_not_raised(self):
        self.fake_backup()
        with mock.patch.object(backup, "drill_restore", side_effect=RuntimeError("boom")):
            row = rd.start(sync=True)
        row.refresh_from_db()
        self.assertEqual((row.status, row.message), ("failed", "RuntimeError: boom"))

    def test_the_newest_backup_is_used_unless_one_is_named_and_a_bad_name_is_refused(self):
        self.fake_backup("crm-backup-20261101-070000.zip")
        self.fake_backup("crm-backup-20261119-070000.zip")
        with mock.patch.object(backup, "drill_restore", return_value={"records": 1, "kinds": 1, "kind": "portable", "seconds": 1}):
            self.assertEqual(rd.start(sync=True).backup_name, "crm-backup-20261119-070000.zip")
            self.assertEqual(rd.start("crm-backup-20261101-070000.zip", sync=True).backup_name, "crm-backup-20261101-070000.zip")
        for bad in ("../../etc/passwd", "crm-backup-20200101-000000.zip", "nonsense.zip"):
            with self.assertRaises(rd.DrillError):
                rd.start(bad, sync=True)

    def test_no_backup_means_nothing_to_test(self):
        with self.assertRaises(rd.DrillError):
            rd.start(sync=True)

    def test_only_one_drill_at_a_time_and_a_cut_off_one_does_not_block_forever(self):
        self.fake_backup()
        RestoreTest.objects.create(backup_name="crm-backup-20261119-070000.zip")
        with self.assertRaises(rd.DrillError):
            rd.start(sync=True)
        RestoreTest.objects.update(started_at=timezone.now() - timedelta(hours=2))
        with mock.patch.object(backup, "drill_restore", return_value={"records": 1, "kinds": 1, "kind": "portable", "seconds": 1}):
            rd.start(sync=True)
        self.assertEqual(RestoreTest.objects.filter(status="failed").count(), 1)                    # the old one was marked cut off
        self.assertIn("cut off", RestoreTest.objects.filter(status="failed").get().message)


class Reminders(Base):
    def test_never_tested_is_overdue_only_when_there_is_a_backup(self):
        self.assertFalse(rd.overdue())
        self.fake_backup()
        s = rd.summary()
        self.assertTrue(s["overdue"])
        self.assertIn("never", s["why"])

    def test_a_recent_pass_is_fine_and_an_old_one_is_not(self):
        self.fake_backup()
        self.done("passed", days_ago=3)
        self.assertFalse(rd.overdue())
        RestoreTest.objects.all().delete()
        self.done("passed", days_ago=rd.STALE_DAYS + 5)
        s = rd.summary()
        self.assertTrue(s["overdue"])
        self.assertIn("days ago", s["why"])

    def test_a_failure_after_the_last_pass_is_overdue_again(self):
        self.fake_backup()
        self.done("passed", days_ago=10)
        self.done("failed", days_ago=1)
        s = rd.summary()
        self.assertTrue(s["overdue"])
        self.assertIn("failed", s["why"])

    def test_the_setup_hub_and_the_weekly_summary_say_so(self):
        self.fake_backup()
        request = RequestFactory().get("/")
        request.user = self.boss
        self.assertEqual(hubs._counts(request, {"backup_test"})["backup_test"], 1)
        att = executive_summary.build()["attention"]
        self.assertIn("backups", [a["url_name"] for a in att])
        self.done("passed", days_ago=2)
        self.assertEqual(hubs._counts(request, {"backup_test"})["backup_test"], 0)
        self.assertNotIn("backups", [a["url_name"] for a in executive_summary.build()["attention"]])


class Page(Base):
    def test_the_backups_page_shows_the_drill_and_what_is_overdue(self):
        self.fake_backup()
        self.client.force_login(self.boss)
        r = self.client.get(reverse("backups"))
        self.assertContains(r, 'id="bk-drill"')
        self.assertContains(r, "No drill has been run yet.")
        self.assertContains(r, "never been test-restored")
        self.done("passed", days_ago=2)
        r = self.client.get(reverse("backups"))
        self.assertContains(r, "Last passed:")
        self.assertNotContains(r, "bk-drill-overdue")

    def test_a_failed_drill_and_a_running_one_are_shown(self):
        self.fake_backup()
        self.client.force_login(self.boss)
        row = self.done("failed", days_ago=0)
        RestoreTest.objects.filter(pk=row.pk).update(message="The numbers did not match. core.job: the backup has 5, the scratch copy has 4.")
        self.assertContains(self.client.get(reverse("backups")), "The last drill failed")
        RestoreTest.objects.create(backup_name="crm-backup-20261119-070000.zip")
        r = self.client.get(reverse("backups"))
        self.assertContains(r, "A drill is running")
        self.assertContains(r, 'http-equiv="refresh"')

    def test_the_button_starts_a_drill_for_owners_only(self):
        self.fake_backup()
        self.client.force_login(self.boss)
        with mock.patch.object(rd.threading, "Thread") as thread:
            r = self.client.post(reverse("backup_drill"), follow=True)
        self.assertContains(r, "The restore drill has started")
        thread.assert_called_once()
        self.assertEqual(RestoreTest.objects.count(), 1)
        self.assertEqual(RestoreTest.objects.get().run_by, self.boss)
        again = self.client.post(reverse("backup_drill"), follow=True)
        self.assertContains(again, "already running")
        lab = get_user_model().objects.create_user("lab", password="pw", is_staff=True)
        Employee.objects.create(name="Lab", role="laborer", user=lab)
        self.client.force_login(lab)
        self.assertEqual(self.client.post(reverse("backup_drill")).status_code, 403)

    def test_with_no_backup_the_button_explains(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.post(reverse("backup_drill"), follow=True), "no backup to test yet")


class Refusals(Base):
    def test_a_missing_damaged_or_empty_backup_fails_clearly_and_fast(self):
        with self.assertRaises(backup.BackupError):
            backup.drill_restore(Path(self.dir) / "nope.zip")
        notzip = Path(self.dir) / "crm-backup-20261119-070001.zip"
        notzip.write_bytes(b"this is not a zip")
        with self.assertRaises(backup.BackupError):
            backup.drill_restore(notzip)
        empty = Path(self.dir) / "crm-backup-20261119-070002.zip"
        with zipfile.ZipFile(empty, "w") as z:
            z.writestr("readme.txt", "no database here")
        with self.assertRaises(backup.BackupError):
            backup.drill_restore(empty)
        unreadable = self.fake_backup("crm-backup-20261119-070003.zip", payload=b"[]")
        with self.assertRaisesRegex(backup.BackupError, "not readable"):
            backup.drill_restore(unreadable)

    def test_an_sqlite_file_backup_is_checked_by_opening_it(self):
        db = Path(self.dir) / "x.sqlite3"
        con = sqlite3.connect(db)
        con.execute("create table t (a integer)")
        con.executemany("insert into t values (?)", [(1,), (2,), (3,)])
        con.commit()
        con.close()
        p = Path(self.dir) / "crm-backup-20261119-070004.zip"
        with zipfile.ZipFile(p, "w") as z:
            z.write(db, "db.sqlite3")
        out = backup.drill_restore(p)
        self.assertEqual((out["kind"], out["kinds"], out["records"]), ("file", 1, 3))

    def test_the_worker_refuses_to_run_anywhere_but_on_a_scratch_database(self):
        out = StringIO()
        with mock.patch("sys.stdout", out), self.assertRaises(SystemExit) as cm:
            call_command("drill_worker", "whatever.json")
        self.assertEqual(cm.exception.code, 2)
        self.assertIn('"ok": false', out.getvalue())
        out = StringIO()
        with mock.patch.dict("os.environ", {backup.DRILL_ENV: "C:/somewhere/else.sqlite3"}), mock.patch("sys.stdout", out), self.assertRaises(SystemExit):
            call_command("drill_worker", "whatever.json")
        self.assertIn("only runs inside a restore drill", out.getvalue())


class Command(Base):
    def test_verify_backup_reports_a_pass_and_a_failure(self):
        p = self.fake_backup()
        out = StringIO()
        with mock.patch.object(backup, "drill_restore", return_value={"records": 99, "kinds": 7, "kind": "portable", "seconds": 12}):
            call_command("verify_backup", str(p), stdout=out)
        self.assertIn("DRILL PASSED: 99 records in 7 kinds", out.getvalue())
        with mock.patch.object(backup, "drill_restore", side_effect=backup.BackupError("It did not load.")):
            with self.assertRaisesRegex(CommandError, "DRILL FAILED: It did not load."):
                call_command("verify_backup", p.name, stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command("verify_backup", "missing.zip", stdout=StringIO())


class RealDrill(Base):
    """The whole thing, for real: make a backup, restore it into a scratch database in a separate process (this takes a minute or two), and check nothing live changed."""

    def test_a_real_backup_restores_into_a_scratch_copy_and_the_live_data_is_untouched(self):
        from ..models import Contact
        for n in range(3):
            Contact.objects.create(name=f"Drill Customer {n}")
        before = Contact.objects.count()
        made = backup.make_backup(portable=True, prune=False)
        out = backup.drill_restore(made.path)
        self.assertEqual(out["kind"], "portable")
        self.assertGreaterEqual(out["records"], before)
        self.assertGreater(out["kinds"], 5)
        self.assertEqual(Contact.objects.count(), before)                                          # the live database was not touched
        import glob, os
        self.assertEqual(glob.glob(os.path.join(tempfile.gettempdir(), "topside-drill-*")), [])    # and the scratch copy was deleted
