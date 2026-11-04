"""
One-time clean-up (r273): put the estimator back on jobs that came over from Housecall Pro.

The Housecall Pro estimates report has an "Employees" column. The estimate import (r186) kept the name only in the estimate's notes
("Estimator: Name."), never on the job's Estimator field, so reports, follow-up timers and "my leads" could not see it. This reads those notes,
matches each name to an employee, and fills in the Estimator on jobs that have none. A job that already has an Estimator is never touched.
Pure data layer (no HTML); the page is in core/estimator_fix_views.py.
"""
import re
from collections import Counter

from django.db import transaction

from .models import Employee, Estimate, Job

PREFIX = "HCP-"
NOTE = re.compile(r"Estimator:\s*(.+?)\.?\s*$", re.S)
LIMIT = 300
RANK = {"accepted": 0, "declined": 1, "no_answer": 2}


def _key(name):
    return " ".join((name or "").lower().split())


def _names(notes):
    """['Ann Lee', 'Bo Kim'] from '... Estimator: Ann Lee, Bo Kim.' (the import writes it as the last sentence)."""
    m = NOTE.search((notes or "").strip())
    return [" ".join(p.split()) for p in m.group(1).split(",") if p.strip()] if m else []


def scan():
    """
    {'clear': {job_id: emp_id}, 'conflicts': {job_id: [emp_id, ...]}, 'unmatched': Counter(name -> estimates), 'jobs': n}
    clear = every imported estimate of the job points to one matched person; conflicts = estimates name different people (or one names
    several), best guess first (accepted estimate, then the newest).
    """
    by_name = {}
    for e in Employee.objects.order_by("-active", "id"):
        by_name.setdefault(_key(e.name), e.pk)
    per_job, unmatched = {}, Counter()
    rows = (Estimate.objects.filter(source_ref__startswith=PREFIX, job__sales_rep__isnull=True)
            .values_list("job_id", "status", "version", "notes").order_by("job_id"))
    for job_id, status, version, notes in rows:
        names = _names(notes)
        if not names:
            continue
        ids = []
        for n in names:
            if _key(n) in by_name:
                ids.append(by_name[_key(n)])
            else:
                unmatched[n] += 1
        if ids:
            per_job.setdefault(job_id, []).append((RANK.get(status, 3), -version, ids))
    clear, conflicts = {}, {}
    for job_id, items in per_job.items():
        items.sort(key=lambda t: (t[0], t[1]))
        distinct = []
        for _r, _v, ids in items:
            for pk in ids:
                if pk not in distinct:
                    distinct.append(pk)
        if len(distinct) == 1:
            clear[job_id] = distinct[0]
        else:
            conflicts[job_id] = distinct
    return {"clear": clear, "conflicts": conflicts, "unmatched": unmatched, "jobs": len(per_job)}


def find():
    """What the page shows: counts, the employees who will be filled in, up to LIMIT conflicts with their choices, and unmatched names."""
    s = scan()
    emps = {e.pk: e for e in Employee.objects.all()}
    tally = Counter(s["clear"].values())
    conflict_ids = list(s["conflicts"])[:LIMIT]
    jobs = {j.pk: j for j in Job.objects.filter(pk__in=conflict_ids).select_related("primary_contact")}
    rows = [{"job": jobs[pk], "choices": [emps[i] for i in s["conflicts"][pk] if i in emps]} for pk in conflict_ids if pk in jobs]
    return {"clear": len(s["clear"]), "by_person": [(emps[pk], n) for pk, n in tally.most_common() if pk in emps],
            "conflicts": len(s["conflicts"]), "rows": rows, "shown": len(rows),
            "unmatched": s["unmatched"].most_common(40), "unmatched_total": len(s["unmatched"])}


def apply(everyone_clear=False, picks=None):
    """
    Set the estimator. everyone_clear fills every clear match; picks is {job_id: employee_id} for conflict jobs (the choice must be one of that
    job's candidates). Only jobs that still have no estimator are changed. Returns {'changed': n, 'skipped': n}.
    """
    s = scan()
    want = dict(s["clear"]) if everyone_clear else {}
    skipped = 0
    for job_id, emp_id in (picks or {}).items():
        if emp_id in s["conflicts"].get(job_id, []):
            want[job_id] = emp_id
        else:
            skipped += 1
    changed = 0
    with transaction.atomic():
        by_emp = {}
        for job_id, emp_id in want.items():
            by_emp.setdefault(emp_id, []).append(job_id)
        for emp_id, ids in by_emp.items():
            for i in range(0, len(ids), 2000):
                changed += Job.objects.filter(pk__in=ids[i:i + 2000], sales_rep__isnull=True).update(sales_rep_id=emp_id)
    return {"changed": changed, "skipped": skipped + len(want) - changed}
