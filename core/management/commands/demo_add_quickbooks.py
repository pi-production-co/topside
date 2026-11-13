"""DEMO COPY ONLY: add fictional QuickBooks costs and planned purchase orders so the Job profit report and job pages have something to show. Safe to run twice.

    python manage.py demo_add_quickbooks
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.demo import qbo as demo_qbo


class Command(BaseCommand):
    help = "DEMO COPY ONLY: add fictional QuickBooks job costs and placed purchase orders."

    def handle(self, *args, **opts):
        if not getattr(settings, "DEMO_MODE", False):
            raise CommandError("This is not a demo copy (CRM_DEMO is not 1), so nothing was added.")
        costed, orders = demo_qbo.add_quickbooks()
        self.stdout.write(self.style.SUCCESS(f"Gave {costed} jobs a QuickBooks cost and added {orders} planned purchase orders."))
