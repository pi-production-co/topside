"""`manage.py usage_counts`: how much each kind of record is used, as totals only (no names, addresses or amounts). See core/usage_counts.py."""
from django.core.management.base import BaseCommand

from core import usage_counts


class Command(BaseCommand):
    help = "Print how many of each kind of record there are (all time and last 12 months). Totals only, safe to share. Changes nothing."

    def handle(self, *args, **options):
        self.stdout.write(usage_counts.as_text(usage_counts.build()), ending="")
