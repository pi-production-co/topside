"""
Rep activity (milestone 2, sales CRM): what each salesperson did in a period, side by side, with a leaderboard.

  Dials            calls placed from Topside (Calls page), by the person on the call
  Talk time        minutes on answered calls placed from Topside
  Conversations    Log a call outcomes "spoke with them" or "visit or estimate set"
  Visits set       Log a call outcome "visit or estimate set"
  Leads / called   new leads assigned to the person in the period, and how many have had a first call (with the median wait)
  Estimates sent   proposals first sent on the person's jobs
  Jobs sold / Sold $   jobs with a sold date in the period that are not lost, on the person's jobs
Logged outcomes are only counted from the day this release was installed (older calls were never recorded one by one).
Pure data layer (no HTML) so it can be unit-tested.
"""
from collections import defaultdict
from datetime import datetime, time

from django.utils import timezone

from . import response_times as rt
from .models import CallRecord, Employee, Job, LeadLog

NO_REP = rt.NO_REP
METRICS = [
    ("dials", "Dials", "n", True), ("talk_min", "Talk time (min)", "n", True), ("conversations", "Conversations", "n", True), ("visits", "Visits set", "n", True),
    ("leads", "New leads", "n", True), ("called", "Called", "n", True), ("median_min", "Median wait to first call", "min", False),
    ("est_sent", "Estimates sent", "n", True), ("sold", "Jobs sold", "n", True), ("revenue", "Sold $", "$", True),
]
KEYS = [m[0] for m in METRICS]


def _bounds(start, end):
    tz = timezone.get_current_timezone()
    return timezone.make_aware(datetime.combine(start, time.min), tz), timezone.make_aware(datetime.combine(end, time.max), tz)


def _blank(name):
    return {"name": name, **{k: 0 for k in KEYS}, "median_min": None, "median_text": "-"}


def build(start, end, sort="revenue"):
    """{'rows': [...], 'total': {...}, 'leaders': [...], 'since': datetime|None}. Rows with no activity are left out."""
    lo, hi = _bounds(start, end)
    rows = defaultdict(lambda: None)
    emp_name = {e.pk: e.name for e in Employee.objects.all()}

    def row(name):
        if rows[name] is None:
            rows[name] = _blank(name)
        return rows[name]

    for c in CallRecord.objects.filter(direction="out", started_at__gte=lo, started_at__lte=hi).select_related("employee"):
        name = c.employee.name if c.employee_id else (emp_name.get(Employee.objects.filter(user=c.started_by).values_list("pk", flat=True).first()) if c.started_by_id else None)
        if not name:
            continue
        r = row(name)
        r["dials"] += 1
        if c.answered:
            r["talk_min"] += round(c.duration_seconds / 60)
    first_log = LeadLog.objects.order_by("at").values_list("at", flat=True).first()
    for who, emp_id, outcome in LeadLog.objects.filter(at__gte=lo, at__lte=hi).values_list("who", "employee_id", "outcome"):
        name = emp_name.get(emp_id) or who or NO_REP
        r = row(name)
        if outcome in ("reached", "appointment"):
            r["conversations"] += 1
        if outcome == "appointment":
            r["visits"] += 1
    lead = rt.leads(start, end)
    for lr in lead["reps"]:
        if lr["name"] == NO_REP and not lr["n"]:
            continue
        r = row(lr["name"])
        r["leads"], r["called"] = lr["n"], lr["contacted"]
        if lr["median"] is not None:
            r["median_min"] = round(lr["median"].total_seconds() / 60)
            r["median_text"] = lr["median_text"]
    for key, e in rt._proposals(lo, hi).items():
        row(e.job.sales_rep.name if e.job.sales_rep_id else NO_REP)["est_sent"] += 1
    for j in Job.objects.filter(sold_at__gte=start, sold_at__lte=end).exclude(stage__key="lost").select_related("sales_rep"):
        r = row(j.sales_rep.name if j.sales_rep_id else NO_REP)
        r["sold"] += 1
        r["revenue"] += j.contract_total_cents
    out = [r for r in rows.values() if r and any(r[k] for k in KEYS)]
    if sort not in KEYS:
        sort = "revenue"
    asc = not dict((m[0], m[3]) for m in METRICS)[sort]
    if asc:
        out.sort(key=lambda r: (r[sort] is None, r[sort] or 0, r["name"]))
    else:
        out.sort(key=lambda r: (-(r[sort] or 0), r["name"]))
    total = _blank("Everyone")
    for r in out:
        for k in KEYS:
            if k != "median_min":
                total[k] += r[k]
    total["median_text"] = lead["summary"]["median_text"]
    leaders = []
    for key, label, kind, high in METRICS:
        if key in ("called", "talk_min"):
            continue
        cands = [r for r in out if r["name"] != NO_REP and r[key] is not None and r[key] > 0]
        if cands:
            best = (max if high else min)(cands, key=lambda r: r[key])
            leaders.append({"key": key, "label": label, "name": best["name"], "value": best["median_text"] if key == "median_min" else best[key], "kind": kind})
    return {"rows": out, "total": total, "leaders": leaders, "since": first_log, "sort": sort}
