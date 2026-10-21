from django.core.management.base import BaseCommand

from core import reminders, task_reminders


class Command(BaseCommand):
    help = ("The hourly job: text tomorrow's customers an appointment reminder, and send each person their morning task list. "
            "Safe to run every hour; nobody is texted or emailed twice.")

    def handle(self, *args, **options):
        r = reminders.run_auto()
        self.stdout.write(f"Reminders: {r['sent']} sent, {r['failed']} failed, {r['skipped']} skipped. {r['note']}".strip())
        t = task_reminders.run_auto()
        self.stdout.write(f"Task reminders: {t['emails']} emails, {t['texts']} texts, {t['failed']} failed, {t['skipped']} skipped. {t['note']}".strip())
