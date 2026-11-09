from django.core.management.base import BaseCommand

from core.models import StageDefinition

STAGES = [
    ("lead", "Lead", "both"),
    ("inspection", "Inspection", "both"),
    ("claim_filed", "Claim filed", "insurance"),
    ("adjuster_meeting", "Adjuster meeting", "insurance"),
    ("estimate", "Estimate", "both"),
    ("awaiting_approval", "Awaiting approval", "both"),
    ("supplementing", "Supplementing", "insurance"),
    ("contracted", "Contracted", "both"),
    ("materials_ordered", "Materials ordered", "both"),
    ("scheduled", "Scheduled", "both"),
    ("in_progress", "In progress", "both"),
    ("complete", "Complete", "both"),
    ("invoiced", "Invoiced", "both"),
    ("depreciation_pending", "Depreciation release pending", "insurance"),
    ("paid", "Paid", "both"),
    ("warranty", "Warranty", "both"),
    ("lost", "Lost / dead", "both"),
    ("closed_out", "Closed out", "both"),
]


class Command(BaseCommand):
    help = "Create or update the default job pipeline stages (safe to re-run)."

    def handle(self, *args, **options):
        for i, (key, label, applies_to) in enumerate(STAGES, start=1):
            StageDefinition.objects.update_or_create(
                key=key,
                defaults={"label": label, "sort_order": i * 10, "applies_to": applies_to},
            )
        self.stdout.write(self.style.SUCCESS(f"{len(STAGES)} stages ready."))
