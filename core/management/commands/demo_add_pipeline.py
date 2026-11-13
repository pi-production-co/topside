"""DEMO COPY ONLY: add earlier-year jobs, prospects and saved reports so the Sales report, prospect conversions and Report builder have something to show.

    python manage.py demo_add_pipeline

Safe to run twice. Refuses unless CRM_DEMO=1. (demo_reset --load runs it too.)
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.demo import pipeline as demo_pipeline


class Command(BaseCommand):
    help = "DEMO COPY ONLY: add sales history, prospects, saved reports and tasks."

    def handle(self, *args, **opts):
        if not getattr(settings, "DEMO_MODE", False):
            raise CommandError("This is not a demo copy (CRM_DEMO is not 1), so nothing was added.")
        jobs, prospects, reports = demo_pipeline.add_history(), demo_pipeline.add_prospects(), demo_pipeline.add_saved_reports()
        tasks = demo_pipeline.add_tasks()
        demo_pipeline.add_holds()
        demo_pipeline.add_deliveries()
        demo_pipeline.add_phases()
        demo_pipeline.add_inspections()
        demo_pipeline.add_change_orders()
        demo_pipeline.add_mentions_and_deps()
        self.stdout.write(self.style.SUCCESS(f"Added {jobs} earlier jobs, {prospects} prospects, {reports} saved reports and task templates ({tasks} tasks in all)."))
