from django.core.management.base import BaseCommand, CommandError

from core import cloud
from core.backup import human_size


class Command(BaseCommand):
    help = "Copy photos and files saved on the server's disk into the cloud (R2) bucket. Nothing is deleted unless you ask."

    def add_arguments(self, parser):
        parser.add_argument("--test", action="store_true", help="Only check that the bucket can be used.")
        parser.add_argument("--remove-local", action="store_true", help="After copying, delete the disk copies that are safely in the bucket.")

    def handle(self, *args, **opts):
        if not cloud.active():
            raise CommandError("Cloud storage is not switched on. Set R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY and R2_BUCKET first.")
        ok, msg = cloud.test_connection()
        self.stdout.write(msg)
        if not ok:
            raise CommandError("Fix the connection first.")
        if opts["test"]:
            return
        r = cloud.copy_to_cloud()
        self.stdout.write(self.style.SUCCESS(f"Copied {r['copied']} file(s), {human_size(r['bytes'])}."))
        for n, why in r["failed"]:
            self.stderr.write(f"Could not copy {n}: {why}")
        if r["failed"]:
            raise CommandError(f"{len(r['failed'])} file(s) did not copy. Run it again.")
        if opts["remove_local"]:
            self.stdout.write(f"Removed {cloud.remove_copied_local()} copied file(s) from the disk.")
