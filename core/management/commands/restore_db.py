from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core import backup


class Command(BaseCommand):
    help = "Replace the database with one from a backup zip. Stop the CRM server first."

    def add_arguments(self, parser):
        parser.add_argument("file", help="A backup zip (a bare file name is looked for in the backups folder).")
        parser.add_argument("--yes", action="store_true", help="Do not ask for confirmation.")

    def handle(self, *args, **opts):
        p = Path(opts["file"])
        if not p.exists() and backup.valid_name(opts["file"]):
            p = backup.backup_dir() / opts["file"]
        if not p.exists():
            raise CommandError(f"Can't find {opts['file']}")
        if not opts["yes"]:
            self.stdout.write(f"This replaces EVERYTHING in the CRM with the contents of {p.name}.")
            self.stdout.write("A backup of the current data is made first. Make sure the CRM server is stopped.")
            if input("Type YES to continue: ").strip() != "YES":
                raise CommandError("Cancelled. Nothing was changed.")
        try:
            safety = backup.restore_backup(p)
        except backup.BackupError as e:
            raise CommandError(str(e))
        self.stdout.write(self.style.SUCCESS(f"Restored from {p.name}."))
        self.stdout.write(f"Your data from just before is saved as {safety.path.name}.")
