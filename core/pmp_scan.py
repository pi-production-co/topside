"""
One-time clean-up (r184): switch gutter cleanings to the PMP job type.

Before r184 there was no PMP type, so a gutter cleaning came in from Housecall Pro as Repair (or Retail). This lists the Repair and Retail jobs whose
name or notes say "PMP" or "gutter cleaning" and turns the ticked ones into PMP jobs. Nothing else on the job changes. Insurance, Commercial and
jobs that are already PMP are never listed. Pure data layer (no HTML); the page is in core/sort_views.py.
"""
import re

from django.db import transaction

from .models import Job, Note

PATTERN = re.compile(r"\bpmp\b|gutter[s]?\s*(?:clean|flush|clear)|(?:clean|flush|clear)(?:ing|ed|out)?\s*(?:out\s*)?(?:of\s*)?(?:the\s*)?(?:\w+\s+)?gutters?", re.I)
LIMIT = 500
FROM_TYPES = (Job.JobType.REPAIR, Job.JobType.RETAIL)


def _snippet(text, width=140):
    m = PATTERN.search(text)
    start = max((m.start() if m else 0) - 40, 0)
    out = " ".join(text[start:start + width].split())
    return ("…" if start else "") + out + ("…" if len(text) > start + width else "")


def find():
    """{'rows': [{'job', 'text', 'where'}], 'total', 'shown'} for Repair/Retail jobs that look like gutter cleanings."""
    jobs = {j.pk: j for j in Job.objects.filter(job_type__in=FROM_TYPES).select_related("primary_contact", "stage")}
    notes = {}
    for jid, body in Note.objects.filter(job_id__in=list(jobs)).order_by("created_at").values_list("job_id", "body"):
        notes.setdefault(jid, []).append(body)
    rows = []
    for pk, job in jobs.items():
        if PATTERN.search(job.name or ""):
            rows.append({"job": job, "text": job.name, "where": "job name"})
        elif pk in notes and PATTERN.search("\n".join(notes[pk])):
            rows.append({"job": job, "text": _snippet("\n".join(notes[pk])), "where": "notes"})
    rows.sort(key=lambda r: (r["where"] != "job name", r["job"].job_number or ""))
    return {"rows": rows[:LIMIT], "total": len(rows), "shown": min(len(rows), LIMIT)}


def apply(job_ids):
    """Make the given jobs PMP. Only jobs that are still Repair or Retail are changed. Returns {'changed': n, 'skipped': n}."""
    ids = set(job_ids)
    with transaction.atomic():
        changed = Job.objects.filter(pk__in=ids, job_type__in=FROM_TYPES).update(job_type=Job.JobType.PMP, work_type=Job.WorkType.PMP)       # r396: the Job type people see too
    return {"changed": changed, "skipped": len(ids) - changed}
