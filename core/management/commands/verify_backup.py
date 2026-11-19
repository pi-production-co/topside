"""Prove that a backup zip can really be restored, without touching your data.

    python manage.py verify_backup crm-backup-YYYYMMDD-HHMMSS.zip

It loads the backup into a brand-new scratch database in a separate process (the live or local database is never used), checks that every kind of record came back in the right number
and that no link is broken, then deletes the scratch copy. It takes a few minutes. This is the same drill as the button on Setup > Backups, for a backup file you have downloaded.
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core import backup


class Command(BaseCommand):
    help = "Restore a backup into a throwaway scratch database and check it (changes nothing)."

    def add_arguments(self, parser):
        parser.add_argument("file", help="A backup zip (a bare file name is looked for in the backups folder).")

    def handle(self, *args, **opts):
        p = Path(opts["file"])
        if not p.exists() and backup.valid_name(opts["file"]):
            p = backup.backup_dir() / opts["file"]
        if not p.exists():
            raise CommandError(f"Can't find {opts['file']}")
        self.stdout.write(f"Restoring {p.name} into a scratch copy. This takes a few minutes...")
        try:
            r = backup.drill_restore(p)
        except backup.BackupError as e:
            raise CommandError(f"DRILL FAILED: {e}")
        what = "the file opened and passed its integrity check" if r["kind"] == "file" else "every kind of record came back in the right number and no link was broken"
        self.stdout.write(self.style.SUCCESS(f"DRILL PASSED: {r['records']:,} records in {r['kinds']} kinds; {what}. ({r['seconds']} seconds. Nothing was changed.)"))
