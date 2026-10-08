from django.core.management.base import BaseCommand, CommandError

from core import backup


class Command(BaseCommand):
    help = "Make a dated backup zip of the database (safe while the CRM is running)."

    def add_arguments(self, parser):
        parser.add_argument("--media", action="store_true", help="Also include uploaded files (media folder).")
        parser.add_argument("--portable", action="store_true", help="Use the portable format (works with any database; needed to move from SQLite to PostgreSQL).")
        parser.add_argument("--no-prune", action="store_true", help="Do not thin out old backups.")

    def handle(self, *args, **opts):
        try:
            r = backup.make_backup(include_media=opts["media"], prune=not opts["no_prune"], portable=True if opts["portable"] else None)
        except backup.BackupError as e:
            raise CommandError(str(e))
        self.stdout.write(self.style.SUCCESS(f"Backup saved: {r.path}  ({backup.human_size(r.size)}, {r.rows} rows checked)"))
        for w in r.warnings:
            self.stderr.write(self.style.WARNING(w))
        if r.pruned:
            self.stdout.write(f"Removed {len(r.pruned)} old backup(s).")
