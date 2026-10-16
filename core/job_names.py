"""The job naming convention: "Re-roof 2026.10.02", "Repair 2025.02.14" (what the job is, then the day it started).

Matches the sub-customer names QuickBooks uses, so a job's name in Topside is the name its invoices are filed under there.
New jobs get a suggestion filled in (the person can type anything over it); jobs already in the system are left as they are.
"""
from django.utils import timezone

PREFIXES = {"retail": "Re-roof", "insurance": "Re-roof", "repair": "Repair", "commercial": "Commercial"}
DEFAULT_PREFIX = "Re-roof"


def prefix_for(job_type):
    return PREFIXES.get(job_type, DEFAULT_PREFIX)


def suggest(job_type, day=None):
    day = day or timezone.localdate()
    return f"{prefix_for(job_type)} {day:%Y.%m.%d}"
