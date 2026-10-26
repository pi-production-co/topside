from datetime import date

from django.core.management.base import BaseCommand, CommandError

from core import ninety, ninety_measures as nm, ninety_sync


class Command(BaseCommand):
    help = "Send last full week's numbers to the Ninety scorecard (or the week containing --week YYYY-MM-DD). Same as the Send now button."

    def add_arguments(self, parser):
        parser.add_argument("--week", help="Any date inside the week to send, as YYYY-MM-DD. Default: the last full week.")

    def handle(self, *args, **options):
        if not ninety.configured():
            raise CommandError("NINETY_API_TOKEN is not set.")
        start = nm.week_of(date.fromisoformat(options["week"]))[0] if options["week"] else nm.last_full_week()[0]
        results = ninety_sync.push(start)
        if not results:
            raise CommandError("No number is linked to a Ninety row yet (Setup > Ninety scorecard).")
        for r in results:
            self.stdout.write(f"{r['status']:8} {r['label']}: {r['value']} {r['message']}".strip())
