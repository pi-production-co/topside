"""DEMO COPY ONLY: add fictional clocked hours (job, shop, travel and training time) so Payroll hours has something to show. Safe to run twice.

    python manage.py demo_add_payroll
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.demo import payroll as demo_payroll


class Command(BaseCommand):
    help = "DEMO COPY ONLY: add fictional clocked hours for the last few weeks."

    def handle(self, *args, **opts):
        if not getattr(settings, "DEMO_MODE", False):
            raise CommandError("This is not a demo copy (CRM_DEMO is not 1), so nothing was added.")
        n = demo_payroll.add_payroll()
        self.stdout.write(self.style.SUCCESS(f"Added {n} time entries." if n else "Nothing to add (no field crew or open jobs, or already added)."))
