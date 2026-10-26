"""
Sales report: leads, estimates sent, jobs sold and closing ratios, by sales rep, project manager, lead source, job type or month, for three years side by side.

Definitions (all from the jobs and estimates already in Topside):
* Lead: a job, counted in the year it was created (its first stage, usually Lead). Jobs brought in from Housecall Pro count on their Housecall Pro created date.
* Jobs sold: a job with a sold date in the period that is not in Lost. Sold $ is the contract total.
* Estimate: one proposal, which is one job and version (Good / Better / Best options of a version count once). Counted in the year it was sent.
* Leads to sold %: of the jobs created in the year, how many are sold now. Estimates to sold %: of the proposals sent in the year, how many were accepted.
* Days to sell: days from the job being created to its sold date, for jobs sold in the period.
Year to date compares each year from January 1 up to the same day of the year as today. No HTML in here, so it can be unit-tested.
"""
import csv
import io
from datetime import date, datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone

from .models import Employee, Estimate, Job

GROUPS = {"rep": "Estimator", "pm": "Project manager", "source": "Lead source", "type": "Job type", "work": "Work type", "customer": "Customer type", "month": "Month"}
METRICS = {
    "leads": ("Leads", "n"), "est_sent": ("Estimates sent", "n"), "sold": ("Jobs sold", "n"), "revenue": ("Sold $", "$"),
    "lead_rate": ("Leads to sold %", "%"), "est_rate": ("Estimates to sold %", "%"), "avg_size": ("Average job $", "$"), "days": ("Days to sell", "d"),
}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
NO_REP = "Nobody assigned"
NO_SOURCE = "Not recorded"
NO_CLASS = "Not filled in"
YEARS = 3


def _start(d):
    return timezone.make_aware(datetime.combine(d, time.min), timezone.get_current_timezone())


def window(year, today, ytd):
    """(first day, last day) for a year, or January 1 to the same day of the year as today."""
    last = date(year, 12, 31)
    if ytd:
        try:
            last = date(year, today.month, today.day)
        except ValueError:                      # February 29
            last = date(year, today.month, 28)
    return date(year, 1, 1), last


def _group_key(group, rep, source, jtype, when, pm=None, work="", cust=""):
    if group == "rep":
        return rep or NO_REP
    if group == "pm":
        return pm or NO_REP
    if group == "source":
        return (source or "").strip() or NO_SOURCE
    if group == "type":
        return dict(Job.JobType.choices).get(jtype, jtype)
    if group == "work":
        return dict(Job.WorkType.choices).get(work, NO_CLASS)
    if group == "customer":
        return dict(Job.CustomerType.choices).get(cust, NO_CLASS)
    return when.month


def _label(group, key):
    return MONTHS[key - 1] if group == "month" else key


def _blank():
    return {"leads": 0, "lead_sold": 0, "est_sent": 0, "est_won": 0, "sold": 0, "revenue": 0, "days_total": 0, "days_n": 0}


def _finish(c):
    c = dict(c)
    c["lead_rate"] = round(100 * c["lead_sold"] / c["leads"], 1) if c["leads"] else None
    c["est_rate"] = round(100 * c["est_won"] / c["est_sent"], 1) if c["est_sent"] else None
    c["avg_size"] = round(c["revenue"] / c["sold"]) if c["sold"] else None
    c["days"] = round(c["days_total"] / c["days_n"]) if c["days_n"] else None
    return c


def build(group="rep", years=None, ytd=False, today=None, job_type="", rep_id=None, pm_id=None, work_type="", customer_type=""):
    """{'years': [..], 'rows': [{'key','label','by_year': {year: metrics}}], 'totals': {year: metrics}, ...}. Newest year first."""
    today = today or timezone.localdate()
    group = group if group in GROUPS else "rep"
    years = years or [today.year - i for i in range(YEARS)]
    wins = {y: window(y, today, ytd) for y in years}
    lo, hi = _start(min(w[0] for w in wins.values())), _start(max(w[1] for w in wins.values()) + timedelta(days=1))

    cells = {}                                                      # (key, year) -> counts

    def cell(key, year):
        return cells.setdefault((key, year), _blank())

    def year_of(d):
        for y, (a, b) in wins.items():
            if a <= d <= b:
                return y
        return None

    jobs = Job.objects.all()
    if job_type:
        jobs = jobs.filter(job_type=job_type)
    if work_type:
        jobs = jobs.filter(work_type=work_type)
    if customer_type:
        jobs = jobs.filter(customer_type=customer_type)
    if rep_id:
        jobs = jobs.filter(sales_rep_id=rep_id)
    if pm_id:
        jobs = jobs.filter(project_manager_id=pm_id)
    seen_labels = {}

    def key_for(rep, source, jtype, when, pm=None, work="", cust=""):
        k = _group_key(group, rep, source, jtype, when, pm, work, cust)
        if group == "source":
            low = k.casefold()
            k = seen_labels.setdefault(low, k)                      # "referral" and "Referral" are one source
        return k

    # leads (created in the window) and how many of them are sold now; jobs sold in the window
    first, last = min(w[0] for w in wins.values()), max(w[1] for w in wins.values())
    q = jobs.filter(Q(created_at__gte=lo, created_at__lt=hi) | Q(sold_at__gte=first, sold_at__lte=last))
    for j in q.values("created_at", "sold_at", "stage__key", "sales_rep__name", "project_manager__name", "lead_source", "job_type", "work_type", "customer_type", "contract_total_cents"):
        created = timezone.localtime(j["created_at"]).date()
        lost = j["stage__key"] == "lost"
        sold = j["sold_at"] and not lost
        y = year_of(created)
        if y is not None:
            c = cell(key_for(j["sales_rep__name"], j["lead_source"], j["job_type"], created, j["project_manager__name"], j["work_type"], j["customer_type"]), y)
            c["leads"] += 1
            if sold:
                c["lead_sold"] += 1
        if sold:
            ys = year_of(j["sold_at"])
            if ys is not None:
                c = cell(key_for(j["sales_rep__name"], j["lead_source"], j["job_type"], j["sold_at"], j["project_manager__name"], j["work_type"], j["customer_type"]), ys)
                c["sold"] += 1
                c["revenue"] += j["contract_total_cents"] or 0
                c["days_total"] += max((j["sold_at"] - created).days, 0)
                c["days_n"] += 1

    # estimates: one proposal per job and version
    ests = Estimate.objects.filter(job__in=jobs).values("job_id", "version", "status", "sent_at", "created_at", "job__sales_rep__name", "job__project_manager__name", "job__lead_source", "job__job_type", "job__work_type", "job__customer_type")
    props = {}
    for e in ests.iterator(chunk_size=2000):
        p = props.setdefault((e["job_id"], e["version"]), {"sent": None, "won": False, "e": e})
        if e["status"] != "draft" or e["sent_at"]:
            when = e["sent_at"] or e["created_at"]
            if p["sent"] is None or when < p["sent"]:
                p["sent"] = when
        if e["status"] == "accepted":
            p["won"] = True
    for p in props.values():
        if p["sent"] is None:
            continue
        d = timezone.localtime(p["sent"]).date()
        y = year_of(d)
        if y is None:
            continue
        e = p["e"]
        c = cell(key_for(e["job__sales_rep__name"], e["job__lead_source"], e["job__job_type"], d, e["job__project_manager__name"], e["job__work_type"], e["job__customer_type"]), y)
        c["est_sent"] += 1
        if p["won"]:
            c["est_won"] += 1

    keys = {k for k, _ in cells}
    totals = {y: _blank() for y in years}
    for (k, y), c in cells.items():
        for f, v in c.items():
            totals[y][f] += v
    rows = []
    for k in keys:
        by_year = {y: _finish(cells.get((k, y), _blank())) for y in years}
        rows.append({"key": k, "label": _label(group, k), "by_year": by_year, "sold_total": sum(by_year[y]["revenue"] for y in years),
                     "leads_total": sum(by_year[y]["leads"] for y in years)})
    if group == "month":
        rows.sort(key=lambda r: r["key"])
    else:
        rows.sort(key=lambda r: (-r["by_year"][years[0]]["revenue"], -r["sold_total"], -r["leads_total"], str(r["label"]).lower()))
    return {"group": group, "group_label": GROUPS[group], "years": years, "ytd": ytd, "rows": rows, "totals": {y: _finish(t) for y, t in totals.items()},
            "windows": wins, "today": today}


def fmt(metric, value):
    if value is None:
        return "-"
    kind = METRICS[metric][1]
    if kind == "$":
        return f"${value / 100:,.0f}"
    if kind == "%":
        return f"{value:g}%"
    return f"{value:,}"


def change(metric, new, old):
    """A short 'vs last year' text, or ''."""
    if new is None or old is None:
        return ""
    kind = METRICS[metric][1]
    if kind == "%":
        d = round(new - old, 1)
        return f"{d:+g} pts" if d else "same"
    if not old:
        return "new" if new else ""
    pct = round(100 * (new - old) / old)
    return f"{pct:+d}%" if pct else "same"


def rep_choices():
    return list(Employee.objects.filter(sold_jobs__isnull=False).distinct().order_by("name").values_list("pk", "name"))


def pm_choices():
    return list(Employee.objects.filter(managed_jobs__isnull=False).distinct().order_by("name").values_list("pk", "name"))


def to_csv(rep):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([rep["group_label"], "Year" + (" (year to date)" if rep["ytd"] else ""), "Leads", "Leads now sold", "Leads to sold %", "Estimates sent", "Estimates won",
                "Estimates to sold %", "Jobs sold", "Sold $", "Average job $", "Days to sell"])
    for r in [*rep["rows"], {"label": "All", "by_year": rep["totals"]}]:
        for y in rep["years"]:
            c = r["by_year"][y]
            w.writerow([r["label"], y, c["leads"], c["lead_sold"], c["lead_rate"] if c["lead_rate"] is not None else "", c["est_sent"], c["est_won"],
                        c["est_rate"] if c["est_rate"] is not None else "", c["sold"], f"{c['revenue'] / 100:.2f}",
                        f"{c['avg_size'] / 100:.2f}" if c["avg_size"] is not None else "", c["days"] if c["days"] is not None else ""])
    return out.getvalue()
