"""
QuickBooks Desktop: fill in each job's Estimator from its Rep in QuickBooks (r395).

QuickBooks keeps a Rep (initials, from its Sales Rep list) on each customer and job. The read-only pull (core/qbd.py) now keeps that Rep on each customer:job
record and also pulls the Sales Rep list (initials -> the employee or name behind them). Here the office ties each set of initials to a Topside employee
(Employee.qb_rep), then:

  * a matched job with no Estimator gets the person behind its QuickBooks Rep ("fill blanks"); nothing already set is ever overwritten in bulk
  * a job whose Estimator is someone else is listed as a difference, for a person to settle one at a time ("use QuickBooks' rep" or leave it)
  * a job's own Rep wins; with none, its customer's Rep (QuickBooks often keeps the Rep on the customer only)
  * only jobs matched to QuickBooks on the Match page are looked at (core/qbd_match.py)

Nothing is written to QuickBooks. Every change is saved on the job, so it shows in the job's history.
"""
import re

from django.db import transaction

from .models import Employee, Job, QbdMatch, QbdRecord


def _norm(name):
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def rep_map():
    """{"SR": Employee} for every employee with QuickBooks rep initials."""
    return {e.qb_rep.strip().upper(): e for e in Employee.objects.exclude(qb_rep="")}


def reps():
    """QuickBooks' sales reps, each with the Topside employee tied to it and, when none is, a same-name suggestion."""
    mapped = rep_map()
    by_name = {}
    for e in Employee.objects.order_by("-active", "name"):
        by_name.setdefault(_norm(e.name), e)
    out = []
    for r in QbdRecord.objects.filter(kind="salesrep").order_by("full_name"):
        initials = r.full_name.strip().upper()
        emp = mapped.get(initials)
        out.append({"initials": initials, "who": r.detail, "active": r.active, "employee": emp,
                    "suggestion": None if emp else by_name.get(_norm(r.detail))})
    return out


def _rep_for(rec, customers):
    """The Rep on this job record, or on its customer (walking up Customer:Job:Sub-job)."""
    seen = 0
    while rec is not None and seen < 6:
        if rec.rep:
            return rec.rep.strip().upper()
        rec = customers.get(rec.parent_name) if rec.parent_name else None
        seen += 1
    return ""


def job_reps():
    """
    Every job matched to QuickBooks, with what its QuickBooks Rep says:
      {"fill": [...], "differ": [...], "unknown": {initials: n}, "same": n, "no_rep": n}
    Each row: {"job": Job, "initials", "employee": the person behind the initials}.
    """
    matches = list(QbdMatch.objects.filter(job__isnull=False, confirmed=True).select_related("record", "job", "job__sales_rep", "job__primary_contact"))
    parents = {m.record.parent_name for m in matches if m.record.parent_name}
    customers = {}
    while parents:                                                     # load the customer chain above every matched job, a level at a time
        found = {r.full_name: r for r in QbdRecord.objects.filter(kind="customer", full_name__in=parents)}
        customers.update(found)
        parents = {r.parent_name for r in found.values() if r.parent_name and r.parent_name not in customers}
    mapped = rep_map()
    out = {"fill": [], "differ": [], "unknown": {}, "same": 0, "no_rep": 0}
    for m in matches:
        initials = _rep_for(m.record, customers)
        if not initials:
            out["no_rep"] += 1
            continue
        emp = mapped.get(initials)
        if emp is None:
            out["unknown"][initials] = out["unknown"].get(initials, 0) + 1
            continue
        row = {"job": m.job, "initials": initials, "employee": emp}
        if m.job.sales_rep_id is None:
            out["fill"].append(row)
        elif m.job.sales_rep_id == emp.pk:
            out["same"] += 1
        else:
            out["differ"].append(row)
    out["fill"].sort(key=lambda r: r["job"].job_number or "")
    out["differ"].sort(key=lambda r: r["job"].job_number or "")
    return out


def save_map(pairs):
    """pairs: {initials: employee_id or None}. Ties each set of initials to one employee (and only one)."""
    with transaction.atomic():
        for initials, emp_id in pairs.items():
            initials = initials.strip().upper()[:5]
            if not initials:
                continue
            Employee.objects.filter(qb_rep__iexact=initials).exclude(pk=emp_id or 0).update(qb_rep="")
            if emp_id:
                Employee.objects.filter(pk=emp_id).update(qb_rep=initials)


def fill_blanks():
    """Give every matched job with no Estimator the person behind its QuickBooks Rep. Returns how many jobs changed."""
    n = 0
    for row in job_reps()["fill"]:
        job = Job.objects.filter(pk=row["job"].pk, sales_rep__isnull=True).first()      # still empty now
        if job:
            job.sales_rep = row["employee"]
            job.save(update_fields=["sales_rep", "updated_at"])
            n += 1
    return n


def use_quickbooks(job_id):
    """One job: make its Estimator the person behind its QuickBooks Rep. Returns the employee, or None when the job is not a difference any more."""
    row = next((r for r in job_reps()["differ"] if r["job"].pk == job_id), None)
    if row is None:
        return None
    job = Job.objects.get(pk=job_id)
    job.sales_rep = row["employee"]
    job.save(update_fields=["sales_rep", "updated_at"])
    return row["employee"]
