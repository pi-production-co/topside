from django.core.management.base import BaseCommand

from core import reminders


class Command(BaseCommand):
    help = "Text tomorrow's customers an appointment reminder. Safe to run every hour; nobody is texted twice."

    def handle(self, *args, **options):
        r = reminders.run_auto()
        self.stdout.write(f"Reminders: {r['sent']} sent, {r['failed']} failed, {r['skipped']} skipped. {r['note']}".strip())
