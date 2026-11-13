"""Write the fictional Housecall Pro export files (customers.csv and jobs.csv) used to demo the importer.

    python manage.py demo_hcp_files --out demo_files
"""
from pathlib import Path

from django.core.management.base import BaseCommand

from core.demo import hcp as demo_hcp


class Command(BaseCommand):
    help = "Write fictional Housecall Pro customers.csv and jobs.csv (for demos; nothing in them is real)."

    def add_arguments(self, parser):
        parser.add_argument("--out", default="demo_files", help="Folder to write into (default: demo_files).")

    def handle(self, *args, **opts):
        folder = Path(opts["out"])
        folder.mkdir(parents=True, exist_ok=True)
        custs, jobs = demo_hcp.build()
        (folder / "customers.csv").write_text(demo_hcp.to_csv(demo_hcp.CUST_COLS, custs), encoding="utf-8-sig", newline="")
        (folder / "jobs.csv").write_text(demo_hcp.to_csv(demo_hcp.JOB_COLS, jobs), encoding="utf-8-sig", newline="")
        self.stdout.write(self.style.SUCCESS(f"Wrote {len(custs)} customers and {len(jobs)} jobs to {folder}/. Upload them at Setup > Import from Housecall Pro."))
