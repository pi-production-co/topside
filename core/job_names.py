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


def _day(job):
    return job.sold_at or timezone.localdate(job.created_at)


def _squash(text):
    return " ".join((text or "").lower().split())


def blank_jobs():
    from .models import Job
    return Job.objects.filter(name="").select_related("primary_contact").order_by("primary_contact_id", "sold_at", "pk")


def plan(jobs=None):
    """[(job, name)] for every job with no name: its type, then the day it started (the day it was sold, else the day it was made).
    A customer's jobs must have different names (QuickBooks files them under that name), so a repeat gets " 2", " 3"..."""
    from .models import Job
    jobs = list(blank_jobs() if jobs is None else jobs)
    taken = {}
    for cid, name in Job.objects.exclude(name="").filter(primary_contact_id__in={j.primary_contact_id for j in jobs}).values_list("primary_contact_id", "name"):
        taken.setdefault(cid, set()).add(_squash(name))
    out = []
    for job in jobs:
        base = suggest(job.job_type, _day(job))
        mine = taken.setdefault(job.primary_contact_id, set())
        name, n = base, 1
        while _squash(name) in mine:
            n += 1
            name = f"{base} {n}"
        mine.add(_squash(name))
        out.append((job, name))
    return out


def fill_blank(log=None):
    """Give every job with no name the usual one. Names already typed are never touched. Returns how many were named."""
    from .models import Job
    rows = plan()
    for job, name in rows:
        Job.objects.filter(pk=job.pk, name="").update(name=name)
        if log:
            log(job, f"Job name was blank; set to {name}.")
    return len(rows)
