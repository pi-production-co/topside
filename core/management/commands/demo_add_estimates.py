"""DEMO COPY ONLY: add fictional estimates and salespeople so the Estimates dashboard has something to show. Safe to run twice.

    python manage.py demo_add_estimates
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.demo import seed as demo_seed


class Command(BaseCommand):
    help = "DEMO COPY ONLY: add fictional estimates (accepted, out for an answer, drafts, declined)."

    def handle(self, *args, **opts):
        if not getattr(settings, "DEMO_MODE", False):
            raise CommandError("This is not a demo copy (CRM_DEMO is not 1), so nothing was added.")
        self.stdout.write(self.style.SUCCESS(f"Added {demo_seed.add_estimates()} demo estimates."))
