"""Weekly payroll hours: each person's clocked time for a Monday-to-Sunday week, split into job time and shop, travel and training time.

Time on the clock is paid time whether or not it is on a job, so Total is everything clocked (minus unpaid breaks). Job hours is the part
on jobs; the rest is shop, travel and training. Overtime here is simply Total over 40 in the week: a helper for whoever runs payroll,
not payroll advice. An entry counts on the day it was clocked in. No HTML in here, so it can be unit-tested.
"""
import csv
import io
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.utils import timezone

from .models import TimeEntry

OVERTIME_AFTER = Decimal(40)
KINDS = ("job", "shop", "travel", "training", "office")


def week_start(day=None, text=None):
    """The Monday of the week holding `day`; `text` is a YYYY-MM-DD date from the page (ignored when it is not one)."""
    if text:
        try:
            day = date.fromisoformat(text)
        except ValueError:
            pass
    day = day or timezone.localdate()
    return day - timedelta(days=day.weekday())


def _bounds(monday):
    tz = timezone.get_current_timezone()
    lo = timezone.make_aware(datetime.combine(monday, time.min), tz)
    hi = timezone.make_aware(datetime.combine(monday + timedelta(days=7), time.min), tz)
    return lo, hi


def build(monday):
    lo, hi = _bounds(monday)
    entries = TimeEntry.objects.filter(clock_in__gte=lo, clock_in__lt=hi).select_related("employee", "job__site")
    people = {}
    for t in entries:
        r = people.setdefault(t.employee_id, {
            "id": t.employee_id, "name": t.employee.name, "days": [Decimal(0)] * 7, "kinds": {k: Decimal(0) for k in KINDS},
            "total": Decimal(0), "unapproved": 0, "open": 0, "entries": [],
        })
        r["entries"].append(_line(t))
        if t.clock_out is None:
            r["open"] += 1
            continue
        h = t.hours
        r["days"][timezone.localtime(t.clock_in).date().weekday()] += h
        r["kinds"][t.activity] += h
        r["total"] += h
        if not t.approved_at:
            r["unapproved"] += 1
    rows = sorted(people.values(), key=lambda r: r["name"].lower())
    for r in rows:
        r["overtime"] = max(r["total"] - OVERTIME_AFTER, Decimal(0))
        r["other"] = r["total"] - r["kinds"]["job"]
        r["job_travel"] = r["kinds"]["job"] + r["kinds"]["travel"]
        r["entries"].sort(key=lambda e: (e["job_id"] is None, e["job"].lower(), e["clock_in"]))      # r402: by job name; shop, travel and the rest after
        r["unapproved_ids"] = ",".join(str(e["id"]) for e in r["entries"] if not e["approved"] and not e["open"])
    totals = {
        "days": [sum((r["days"][i] for r in rows), Decimal(0)) for i in range(7)],
        "kinds": {k: sum((r["kinds"][k] for r in rows), Decimal(0)) for k in KINDS},
        "total": sum((r["total"] for r in rows), Decimal(0)), "overtime": sum((r["overtime"] for r in rows), Decimal(0)),
        "unapproved": sum(r["unapproved"] for r in rows), "open": sum(r["open"] for r in rows),
    }
    totals["job_travel"] = totals["kinds"]["job"] + totals["kinds"]["travel"]
    return {"monday": monday, "sunday": monday + timedelta(days=6), "rows": rows, "totals": totals,
            "prev": monday - timedelta(days=7), "next": monday + timedelta(days=7)}


def _line(t):
    """One time entry, for the rows shown under each person (r402)."""
    if t.job_id:
        label = t.job.name or str(t.job)
    else:
        label = t.get_activity_display()
    return {"id": t.id, "job_id": t.job_id, "job": label, "activity": t.get_activity_display(), "clock_in": t.clock_in, "clock_out": t.clock_out,
            "break_minutes": t.break_minutes, "hours": t.hours, "open": t.clock_out is None, "approved": bool(t.approved_at),
            "flag": bool(t.geo_flag and not t.geo_reviewed_at)}


def approve(ids, by=None, now=None):
    """Approve these entries (finished, not yet approved). Returns how many."""
    return TimeEntry.objects.filter(pk__in=ids, approved_at__isnull=True, clock_out__isnull=False).update(approved_by=by, approved_at=now or timezone.now())


def _h(value):
    return f"{value:.2f}"


def to_csv(report):
    out = io.StringIO()
    w = csv.writer(out)
    days = [(report["monday"] + timedelta(days=i)).strftime("%a %m/%d") for i in range(7)]
    w.writerow(["Employee", *days, "Job hours", "Shop / yard", "Travel", "Training", "Office", "Total hours", "Overtime (over 40)", "Unapproved entries", "Still clocked in", "Job + travel"])
    for r in report["rows"]:
        w.writerow([r["name"], *[_h(d) for d in r["days"]], *[_h(r["kinds"][k]) for k in KINDS], _h(r["total"]), _h(r["overtime"]), r["unapproved"], r["open"], _h(r["job_travel"])])
    t = report["totals"]
    w.writerow(["All", *[_h(d) for d in t["days"]], *[_h(t["kinds"][k]) for k in KINDS], _h(t["total"]), _h(t["overtime"]), t["unapproved"], t["open"], _h(t["job_travel"])])
    return out.getvalue()
