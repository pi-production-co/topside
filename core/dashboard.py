"""
Dashboard: the page you land on after signing in.

Four groups of numbers, each shown only to people allowed to see that data:
  * Today / schedule   - today's visits, the next 7 days, visits nobody is assigned to
  * Pipeline           - open jobs, their value, stale jobs, a bar per stage
  * Money              - sold, collected, owed to you, overdue, plus 6 months of history
  * Activity           - newest stage moves, notes and calls

"Sold", "collected" and the other period numbers are compared with the period
just before so you can see whether they are going up. Everything is computed
live from the real records (nothing is stored), in a handful of queries.

Pure data layer (no HTML) so it can be unit-tested.
"""
import calendar
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from django.db.models import Count, Q, Sum
from django.db.models.functions import Substr, TruncMonth
from django.utils import timezone

from . import pipeline as pl
from .models import Communication, Contact, Estimate, Invoice, Job, JobStageHistory, Note, Payment, ScheduleEntry
from .schedule import UNASSIGNED_OK_KINDS

RANGES = [("month", "This month"), ("last30", "Last 30 days"), ("year", "This year")]
ACTIVE_VISIT = ("planned", "confirmed", "in_progress")
TOP_REPS = 5
TODAY_LIMIT = 8
ACTIVITY_LIMIT = 8
HISTORY_MONTHS = 6
SMALL_MOVE_PCT = 5       # a change this small is shown in grey
BIG_DROP_PCT = 25        # a drop this big is red; smaller drops are amber
TINY_COUNT = 5           # counts below this on both sides are too small to colour


# --------------------------------------------------------------------------
# Periods
# --------------------------------------------------------------------------
def _clamp_day(year, month, day):
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def period_bounds(key, today):
    """
    (start, end, prev_start, prev_end, label, prev_label); dates are inclusive.
    The previous period is the same length, so the comparison is fair: on the
    10th of the month, "this month" (1st-10th) is compared with the 1st-10th
    of last month.
    """
    key = key if key in dict(RANGES) else "month"
    if key == "last30":
        start = today - timedelta(days=29)
        prev_end = start - timedelta(days=1)
        return start, today, prev_end - timedelta(days=29), prev_end, "the last 30 days", "the 30 days before"
    if key == "year":
        start = date(today.year, 1, 1)
        return start, today, date(today.year - 1, 1, 1), _clamp_day(today.year - 1, today.month, today.day), f"{today.year} so far", f"{today.year - 1} to date"
    start = today.replace(day=1)
    py, pm = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    return start, today, date(py, pm, 1), _clamp_day(py, pm, today.day), f"{today:%B} so far", f"{date(py, pm, 1):%B} to date"


def _dt_range(start, end):
    """Aware datetime bounds [start 00:00, day after end 00:00) in the local zone."""
    tz = timezone.get_current_timezone()
    return (timezone.make_aware(datetime.combine(start, time.min), tz),
            timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min), tz))


# --------------------------------------------------------------------------
# Result shapes
# --------------------------------------------------------------------------
@dataclass
class Stat:
    key: str
    label: str
    value: int
    prev: int
    money: bool = False
    sub: str = ""           # e.g. "12 jobs"

    @property
    def change(self):
        """Percent change vs the previous period, or None when there is nothing to compare with."""
        if not self.prev:
            return None
        return round((self.value - self.prev) / abs(self.prev) * 100)

    @property
    def tone(self):
        """How loudly to colour the change: small moves and tiny numbers stay grey, a mild drop is amber, only a big drop is red."""
        ch = self.change
        if ch is None or abs(ch) <= SMALL_MOVE_PCT:
            return "same"
        if not self.money and max(self.value, self.prev) < TINY_COUNT:
            return "same"
        if self.value > self.prev:
            return "up"
        return "down" if ch <= -BIG_DROP_PCT else "dip"

    @property
    def direction(self):
        if self.value > self.prev:
            return "up"
        if self.value < self.prev:
            return "down"
        return "same"


@dataclass
class Dashboard:
    range_key: str
    label: str
    prev_label: str
    start: date
    end: date
    today: date
    stats: list = field(default_factory=list)
    stages: list = field(default_factory=list)          # [{label, count, value_cents, pct}]
    pipeline: dict = None                               # {open_jobs, open_value_cents, stale_count}
    receivables: dict = None                            # {owed_cents, owed_count, overdue_cents, overdue_count, draft_count}
    history: list = field(default_factory=list)         # [{label, sold_cents, collected_cents, sold_pct, collected_pct}]
    reps: list = field(default_factory=list)            # [{name, count, value_cents, pct}]
    types: list = field(default_factory=list)           # [{key, label, count, value_cents, pct}]
    schedule: dict = None                               # {today: [...], today_count, week_count, unassigned_count}
    activity: list = field(default_factory=list)
    weather: list = field(default_factory=list)         # risky days with weather-sensitive visits (core/weather.py)
    estimates_waiting: int = None


# --------------------------------------------------------------------------
# Building blocks
# --------------------------------------------------------------------------
def _sold(start, end):
    row = Job.objects.filter(sold_at__range=(start, end)).aggregate(n=Count("id"), v=Sum("contract_total_cents"))
    return row["n"] or 0, row["v"] or 0


def _collected(start, end):
    return Payment.objects.filter(received_at__range=(start, end)).aggregate(v=Sum("amount_cents"))["v"] or 0


def _count_created(model, start, end):
    """New customers / jobs made in the range. Records brought in from Housecall Pro are not new, so they are left out."""
    lo, hi = _dt_range(start, end)
    return model.objects.filter(created_at__gte=lo, created_at__lt=hi).filter(hcp_id="").count()


def _pct(value, top):
    return max(round(value / top * 100), 2) if top and value > 0 else 0


def _receivables(today):
    owed = overdue = owed_n = overdue_n = 0
    invoices = Invoice.objects.filter(status=Invoice.Status.SENT).prefetch_related("lines", "payments")
    for inv in invoices:
        paid = sum(p.amount_cents for p in inv.payments.all())
        balance = inv.total_cents - paid
        if balance <= 0:
            continue
        owed += balance
        owed_n += 1
        if inv.due_date and inv.due_date < today:
            overdue += balance
            overdue_n += 1
    drafts = Invoice.objects.filter(status=Invoice.Status.DRAFT).count()
    return {"owed_cents": owed, "owed_count": owed_n, "overdue_cents": overdue, "overdue_count": overdue_n, "draft_count": drafts}


def _history(today):
    """Sold and collected for each of the last six calendar months, oldest first."""
    months = []
    y, m = today.year, today.month
    for _ in range(HISTORY_MONTHS):
        months.append((y, m))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    months.reverse()
    first = date(months[0][0], months[0][1], 1)
    sold = {r["m"]: r["v"] or 0 for r in Job.objects.filter(sold_at__gte=first).annotate(m=TruncMonth("sold_at")).values("m").annotate(v=Sum("contract_total_cents"))}
    got = {r["m"]: r["v"] or 0 for r in Payment.objects.filter(received_at__gte=first).annotate(m=TruncMonth("received_at")).values("m").annotate(v=Sum("amount_cents"))}
    rows = [{"label": f"{date(y, m, 1):%b}", "sold_cents": sold.get(date(y, m, 1), 0), "collected_cents": max(got.get(date(y, m, 1), 0), 0)} for y, m in months]
    top = max([r["sold_cents"] for r in rows] + [r["collected_cents"] for r in rows] + [0])
    for r in rows:
        r["sold_pct"] = _pct(r["sold_cents"], top)
        r["collected_pct"] = _pct(r["collected_cents"], top)
    return rows


def _sold_breakdowns(start, end):
    jobs = Job.objects.filter(sold_at__range=(start, end))
    reps = list(jobs.values("sales_rep__name").annotate(n=Count("id"), v=Sum("contract_total_cents")).order_by("-v", "sales_rep__name"))
    top = max([r["v"] or 0 for r in reps] + [0])
    rep_rows = [{"name": r["sales_rep__name"] or "No rep", "count": r["n"], "value_cents": r["v"] or 0, "pct": _pct(r["v"] or 0, top)} for r in reps[:TOP_REPS]]
    labels = dict(Job.JobType.choices)
    kinds = list(jobs.values("job_type").annotate(n=Count("id"), v=Sum("contract_total_cents")).order_by("-v"))
    top = max([r["v"] or 0 for r in kinds] + [0])
    type_rows = [{"key": r["job_type"], "label": labels.get(r["job_type"], r["job_type"]), "count": r["n"], "value_cents": r["v"] or 0, "pct": _pct(r["v"] or 0, top)} for r in kinds]
    return rep_rows, type_rows


def _clock(dt):
    return dt.strftime("%I:%M %p").lstrip("0")   # no %-I: Windows


def _schedule(today):
    now = timezone.now()
    day_lo, day_hi = _dt_range(today, today)
    week_lo, week_hi = _dt_range(today, today + timedelta(days=6))
    far_lo, far_hi = _dt_range(today, today + timedelta(days=13))
    live = ScheduleEntry.objects.filter(status__in=ACTIVE_VISIT)

    kinds = dict(ScheduleEntry.Kind.choices)
    rows = list(
        live.filter(starts_at__lt=day_hi, ends_at__gte=day_lo).order_by("starts_at").values(
            "id", "kind", "status", "starts_at", "assigned_crew__name", "assigned_subcontractor__company",
            "job_id", "job__job_number", "job__primary_contact__name", "job__site__address",
        )
    )
    total_today = len(rows)
    today_rows = []
    for r in rows[:TODAY_LIMIT]:
        who = r["assigned_crew__name"] or (f"{r['assigned_subcontractor__company']} (sub)" if r["assigned_subcontractor__company"] else "")
        today_rows.append({
            "id": r["id"], "job_id": r["job_id"], "time": _clock(timezone.localtime(r["starts_at"])), "kind": kinds.get(r["kind"], r["kind"]), "kind_key": r["kind"],
            "customer": r["job__primary_contact__name"], "address": r["job__site__address"], "who": who,
            "status": r["status"],
        })
    week_count = live.filter(starts_at__lt=week_hi, ends_at__gte=week_lo).count()

    # Same rule as the visit list: a visit with no crew, sub or person is unassigned (deliveries excepted).
    far = live.filter(starts_at__lt=far_hi, ends_at__gte=now).exclude(kind__in=UNASSIGNED_OK_KINDS)
    far = far.filter(assigned_crew__isnull=True, assigned_subcontractor__isnull=True, employees__isnull=True)
    return {"today": today_rows, "today_count": total_today, "more_today": max(total_today - len(today_rows), 0),
            "week_count": week_count, "unassigned_count": far.distinct().count()}


def _activity():
    items = []
    for h in JobStageHistory.objects.select_related("job__primary_contact", "to_stage", "from_stage").order_by("-changed_at")[:ACTIVITY_LIMIT]:
        if h.from_stage_id is None:
            text = f"started in {h.to_stage.label}"
        else:
            text = f"{h.from_stage.label} → {h.to_stage.label}"
        items.append({"at": h.changed_at, "kind": "Stage", "who": h.job.primary_contact.name, "job_id": h.job_id, "job": h.job.job_number or f"#{h.job_id}", "text": text})
    # Notes that came in with the Housecall Pro import (no author, on an imported job) would bury what the team just did.
    real = ~(Q(author__isnull=True) & ~Q(job__hcp_id=""))
    for n in Note.objects.filter(real).select_related("job__primary_contact").defer("body").annotate(snip=Substr("body", 1, 90)).order_by("-created_at")[:ACTIVITY_LIMIT]:
        items.append({"at": n.created_at, "kind": "Note", "who": n.job.primary_contact.name, "job_id": n.job_id, "job": n.job.job_number or f"#{n.job_id}", "text": n.snip})
    for c in Communication.objects.select_related("contact", "job").order_by("-sent_at")[:ACTIVITY_LIMIT]:
        arrow = "from" if c.direction == "in" else "to"
        items.append({"at": c.sent_at, "kind": c.get_channel_display(), "who": c.contact.name if c.contact_id else "", "job_id": c.job_id,
                      "job": (c.job.job_number or f"#{c.job_id}") if c.job_id else "", "text": f"{arrow} customer" + (f": {c.body[:80]}" if c.body else "")})
    items.sort(key=lambda i: i["at"], reverse=True)
    out = items[:ACTIVITY_LIMIT]
    for i in out:
        local = timezone.localtime(i["at"])
        i["when"] = f"{local:%b} {local.day}, {_clock(local)}"
        i.pop("at")
    return out


# --------------------------------------------------------------------------
# The whole page
# --------------------------------------------------------------------------
EARLY_DAYS = 5          # through the 5th of a month, "this month" is too thin to mean much


def default_range(today=None):
    """What the dashboard opens on when nobody picked a range: the last 30 days in the first few days of a month, else this month."""
    today = today or timezone.localdate()
    return "last30" if today.day <= EARLY_DAYS else "month"


def build_dashboard(range_key="month", *, schedule=True, pipeline=True, money=True, activity=True, today=None):
    """
    Each flag says whether the viewer may see that group; a group they may not
    see is not even queried (its fields stay empty / None).
    """
    today = today or timezone.localdate()
    key = range_key if range_key in dict(RANGES) else "month"
    start, end, pstart, pend, label, prev_label = period_bounds(key, today)
    d = Dashboard(range_key=key, label=label, prev_label=prev_label, start=start, end=end, today=today)

    if pipeline:
        n, v = _sold(start, end)
        pn, pv = _sold(pstart, pend)
        d.stats.append(Stat("sold", "Sold", v, pv, money=True, sub=f"{n} job{'s' if n != 1 else ''}"))
        d.stats.append(Stat("jobs_sold", "Jobs sold", n, pn))
        done = Job.objects.filter(completed_at__range=(start, end)).count()
        pdone = Job.objects.filter(completed_at__range=(pstart, pend)).count()
        d.stats.append(Stat("completed", "Jobs completed", done, pdone))
        d.stats.append(Stat("new_jobs", "New jobs started", _count_created(Job, start, end), _count_created(Job, pstart, pend)))
        d.stats.append(Stat("new_customers", "New customers", _count_created(Contact, start, end), _count_created(Contact, pstart, pend)))

        board = pl.build_pipeline(today=today)
        open_cols = [c for c in board.columns if not c.closed]
        top = max([c.total_cents for c in open_cols] + [0])
        d.stages = [{"id": c.stage.pk, "label": c.stage.label, "count": len(c.cards), "value_cents": c.total_cents, "pct": _pct(c.total_cents, top), "stale": c.stale_count} for c in open_cols]
        d.pipeline = {"open_jobs": board.job_count, "open_value_cents": board.open_value_cents, "stale_count": board.stale_count, "stale_days": pl.STALE_DAYS}
        d.reps, d.types = _sold_breakdowns(start, end)
        d.estimates_waiting = Estimate.objects.filter(status=Estimate.Status.SENT).count()

    if money:
        d.stats.insert(1 if pipeline else 0, Stat("collected", "Collected", _collected(start, end), _collected(pstart, pend), money=True))
        d.receivables = _receivables(today)
        d.history = _history(today)

    if schedule:
        d.schedule = _schedule(today)
    if activity:
        d.activity = _activity()
    return d


def greeting(now=None):
    hour = timezone.localtime(now or timezone.now()).hour
    return "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"
