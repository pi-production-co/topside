"""The job naming convention: "Re-roof 2026.10.02", "Repair 2025.02.14" (what the job is, then the day it started).

Matches the sub-customer names QuickBooks uses, so a job's name in Topside is the name its invoices are filed under there.
New jobs get a suggestion filled in (the person can type anything over it); jobs already in the system are left as they are.
"""
import re

from django.utils import timezone

# The name says what the work is, never who it is for: no "Commercial" or "Residential" in it.
WORK_LABELS = {"reroof": "Re-roof", "repair": "Repair", "construction": "General Construction", "pmp": "PMP", "emergency": "Emergency tarp"}
PREFIXES = {"retail": "Re-roof", "insurance": "Re-roof", "repair": "Repair", "construction": "General Construction", "commercial": "Re-roof", "pmp": "PMP"}
DEFAULT_PREFIX = "Re-roof"


def prefix_for(job_type, work_type=""):
    """The kind of work: the job's Work type when it has one, else what the old job type implies."""
    return WORK_LABELS.get(work_type) or PREFIXES.get(job_type, DEFAULT_PREFIX)


def suggest(job_type, day=None, work_type=""):
    day = day or timezone.localdate()
    return f"{prefix_for(job_type, work_type)} {day:%Y.%m.%d}"


SUGGESTED = re.compile(r"^(Re-roof|Repair|General Construction|PMP|Emergency tarp|Commercial|Residential) (\d{4}\.\d{2}\.\d{2})$", re.I)


def follow_type(name, work_type):
    """r396: a new job's name that is still a suggestion ("Re-roof 2026.12.04") takes the chosen Job type's word. A typed name is kept."""
    m = SUGGESTED.match((name or "").strip())
    if not m or work_type not in WORK_LABELS:
        return name
    return f"{WORK_LABELS[work_type]} {m.group(2)}"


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
        base = suggest(job.job_type, _day(job), job.work_type)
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


# ---- names that say Commercial or Residential instead of the kind of work ------------------------------------------------------------------
WRONG = re.compile(r"^(commercial|residential)\s+(\d{4}\.\d{2}\.\d{2})(?:\s+\d+)?$", re.I)


def plan_relabel():
    """[(job, new name)] for jobs named like "Commercial 2026.11.10": the same day, but the kind of work in front. The kind of work is the
    job's Work type, else the estimate wording, else what the job type implies. Names a customer already has are skipped past with a 2, 3..."""
    from . import job_class
    from .models import Job
    jobs = [j for j in Job.objects.exclude(name="").select_related("primary_contact").order_by("primary_contact_id", "pk") if WRONG.match(j.name.strip())]
    notes = job_class.descriptions_for([j.pk for j in jobs])
    mine_ids = {j.pk for j in jobs}
    taken = {}
    for cid, pk, name in Job.objects.exclude(name="").filter(primary_contact_id__in={j.primary_contact_id for j in jobs}).values_list("primary_contact_id", "pk", "name"):
        if pk not in mine_ids:
            taken.setdefault(cid, set()).add(_squash(name))
    out = []
    for job in jobs:
        work = job.work_type or job_class.suggest(job.job_type, notes.get(job.pk, ()))[0]
        day = WRONG.match(job.name.strip()).group(2)
        base = f"{prefix_for(job.job_type, work)} {day}"
        mine = taken.setdefault(job.primary_contact_id, set())
        name, n = base, 1
        while _squash(name) in mine:
            n += 1
            name = f"{base} {n}"
        mine.add(_squash(name))
        out.append((job, name))
    return out


def relabel(log=None):
    from .models import Job
    rows = plan_relabel()
    for job, name in rows:
        old = job.name
        Job.objects.filter(pk=job.pk, name=old).update(name=name)
        if log:
            log(job, f"Job name changed from {old} to {name}.")
    return len(rows)
