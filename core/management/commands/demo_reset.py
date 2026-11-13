"""Wipe the business data on a DEMO copy of the app and (optionally) load the fictional Housecall Pro files again.

    python manage.py demo_reset --load

Refuses to run unless the environment variable CRM_DEMO=1 is set, so it can never be pointed at the real app by accident.
Users, stages, branding and settings are kept; customers, jobs and everything attached to them are removed.
"""
import io

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.test.utils import override_settings

from core import hcp_import as hcp
from core.demo import hcp as demo_hcp, payroll as demo_payroll, pipeline as demo_pipeline, qbo as demo_qbo, seed as demo_seed
from core.models import Contact, Employee, HcpImport, Job, Prospect, SavedReport, Subcontractor, TimeEntry


class Command(BaseCommand):
    help = "DEMO COPY ONLY: remove customers/jobs and optionally load the fictional Housecall Pro data."

    def add_arguments(self, parser):
        parser.add_argument("--load", action="store_true", help="Load the fictional Housecall Pro files after clearing.")

    def handle(self, *args, **opts):
        if not getattr(settings, "DEMO_MODE", False):
            raise CommandError("This is not a demo copy (CRM_DEMO is not 1), so nothing was removed.")
        Job.objects.all().delete()
        TimeEntry.objects.all().delete()          # shop, travel and training time has no job, so deleting jobs does not clear it
        Contact.objects.all().delete()
        Prospect.objects.all().delete()
        SavedReport.objects.all().delete()
        Employee.objects.all().delete()
        Subcontractor.objects.all().delete()
        HcpImport.objects.all().delete()
        self.stdout.write("Cleared customers, jobs, people and imports.")
        if opts["load"]:
            call_command("seed_stages", verbosity=0)
            custs, jobs = demo_hcp.build()
            imp = hcp.build_import(None, io.StringIO(demo_hcp.to_csv(demo_hcp.CUST_COLS, custs)), io.StringIO(demo_hcp.to_csv(demo_hcp.JOB_COLS, jobs)))
            with override_settings(HCP_IMPORT_SYNC=True):
                err = hcp.start(imp.pk)
            if err:
                raise CommandError(err)
            imp.refresh_from_db()
            made = demo_seed.add_invoices()
            demo_seed.add_work_items()
            demo_seed.add_estimates()
            demo_pipeline.add_history()
            demo_pipeline.add_prospects()
            demo_pipeline.add_saved_reports()
            demo_pipeline.add_tasks()
            demo_pipeline.add_holds()
            demo_pipeline.add_deliveries()
            demo_pipeline.add_phases()
            demo_pipeline.add_inspections()
            demo_pipeline.add_change_orders()
            demo_pipeline.add_portal()
            demo_pipeline.add_names_and_pmp()
            demo_pipeline.add_mentions_and_deps()
            demo_qbo.add_quickbooks()
            demo_payroll.add_payroll()
            self.stdout.write(f"Added {made} demo invoices with payments.")
            self.stdout.write(self.style.SUCCESS(f"Loaded the fictional data ({imp.message}). Open Setup > Import from Housecall Pro to see the result page."))
