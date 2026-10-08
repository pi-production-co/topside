from django.core.management.base import BaseCommand

from core import roles


class Command(BaseCommand):
    help = "Create the role groups (Owner, Office, Dispatcher, ...). Existing groups are left as you edited them."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Put every role back to the built-in defaults.")

    def handle(self, *args, **opts):
        for name, what in roles.ensure_groups(reset=opts["reset"]).items():
            self.stdout.write(f"{what:8} {name}")
