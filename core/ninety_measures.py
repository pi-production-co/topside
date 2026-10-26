"""
The numbers Topside can send to the Ninety scorecard, worked out for one week (Monday to Sunday, the company's time zone).

Definitions agreed with the office (change them here and in the test file together):
  revenue            money collected: payments received that week, refunds taken off
  backlog            contract value of every job that is sold, not lost and not finished, started or not, AS OF the moment of sending
  leads              jobs created that week
  self_leads         leads whose lead source is "Prospect" (the salespeople brought them in themselves)
  estimates_sent     proposals first sent that week (a job and a version count once, however many options)
  jobs_sold          jobs sold that week (sold date), not lost
  sold_dollars       contract value of those jobs
  close_rate         jobs sold / estimates sent that week, as a percent (left out when no estimates went out)
  jobs_completed     jobs finished that week (completed date)
  missed_margin      jobs finished that week with a margin under MARGIN_FLOOR percent (jobs with no contract or no costs are left out)
  callbacks          jobs flagged Callback that were created that week
  callback_cost      what those callbacks cost us, in dollars

A measure returns a number, or None when there is nothing honest to send (it is then skipped, never sent as zero).
Pure data layer (no HTML) so it can be unit-tested.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from .models import Estimate, Job, Payment

MARGIN_FLOOR = 35                  # percent; a finished job under this counts as a missed margin
SELF_SOURCE = "prospect"           # lead source (any capitals) that means the salespeople found it themselves


def week_of(day):
    """(Monday, Sunday) of the week containing `day`."""
    start = day - timedelta(days=day.weekday())
    return start, start + timedelta(days=6)


def last_full_week(today=None):
    """The week that ended most recently (the one to report on a Monday)."""
    today = today or timezone.localdate()
    return week_of(today - timedelta(days=7))


def _bounds(start, end):
    tz = timezone.get_current_timezone()
    return (timezone.make_aware(datetime.combine(start, time.min), tz), timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min), tz))


def _dollars(cents):
    return (Decimal(int(cents or 0)) / 100).quantize(Decimal("0.01"))


def _not_lost(qs):
    return qs.exclude(stage__key="lost")


def revenue(start, end):
    return _dollars(Payment.objects.filter(received_at__gte=start, received_at__lte=end).aggregate(t=Sum("amount_cents"))["t"])


def backlog(start, end):
    qs = _not_lost(Job.objects.filter(sold_at__isnull=False, completed_at__isnull=True))
    return _dollars(qs.aggregate(t=Sum("contract_total_cents"))["t"])


def _leads(start, end):
    lo, hi = _bounds(start, end)
    return Job.objects.filter(created_at__gte=lo, created_at__lt=hi)


def leads(start, end):
    return Decimal(_leads(start, end).count())


def self_leads(start, end):
    return Decimal(sum(1 for src in _leads(start, end).values_list("lead_source", flat=True) if (src or "").strip().casefold() == SELF_SOURCE))


def _sent_proposals(start, end):
    lo, hi = _bounds(start, end)
    seen, ok = {}, set()
    for e in Estimate.objects.exclude(status="draft").values("job_id", "version", "sent_at", "created_at"):
        when = e["sent_at"] or e["created_at"]
        key = (e["job_id"], e["version"])
        if key not in seen or when < seen[key]:
            seen[key] = when
    for key, when in seen.items():
        if lo <= when < hi:
            ok.add(key)
    return ok


def estimates_sent(start, end):
    return Decimal(len(_sent_proposals(start, end)))


def _sold(start, end):
    return _not_lost(Job.objects.filter(sold_at__gte=start, sold_at__lte=end))


def jobs_sold(start, end):
    return Decimal(_sold(start, end).count())


def sold_dollars(start, end):
    return _dollars(_sold(start, end).aggregate(t=Sum("contract_total_cents"))["t"])


def close_rate(start, end):
    sent = len(_sent_proposals(start, end))
    if not sent:
        return None
    return (Decimal(_sold(start, end).count()) * 100 / sent).quantize(Decimal("0.1"))


def jobs_completed(start, end):
    return Decimal(Job.objects.filter(completed_at__gte=start, completed_at__lte=end).count())


def _finished_rows(start, end):
    from . import profit
    today = timezone.localdate()
    period = "ytd" if start.year == today.year else ("last_year" if start.year == today.year - 1 else "all")
    rep = profit.build({"basis": "completed", "period": period}, today=today)
    return [r for r in rep["rows"] if r["completed"] and start <= r["completed"] <= end]


def missed_margin(start, end):
    rows = [r for r in _finished_rows(start, end) if r["pct"] is not None and "no_costs" not in r["flags"]]
    return Decimal(sum(1 for r in rows if r["pct"] < MARGIN_FLOOR))


def callbacks(start, end):
    return Decimal(_leads(start, end).filter(is_callback=True).count())


def callback_cost(start, end):
    return _dollars(_leads(start, end).filter(is_callback=True).aggregate(t=Sum("callback_cost_cents"))["t"])


# key -> (label, Ninety unit it suits, how it is worked out, function)
MEASURES = {
    "revenue": ("Revenue (money collected)", "dollar", "Payments received that week, refunds taken off.", revenue),
    "backlog": ("Backlog", "dollar", "Contract value of sold jobs that are not finished (started or not), as of the moment you send.", backlog),
    "leads": ("New leads", "number", "Jobs created that week.", leads),
    "self_leads": ("Self-generated leads", "number", 'New leads whose lead source is "Prospect".', self_leads),
    "estimates_sent": ("Estimates sent", "number", "Proposals first sent that week (one per job and version).", estimates_sent),
    "jobs_sold": ("Jobs sold", "number", "Jobs with a sold date that week, not lost.", jobs_sold),
    "sold_dollars": ("Sold dollars", "dollar", "Contract value of the jobs sold that week.", sold_dollars),
    "close_rate": ("Closing rate", "percentage", "Jobs sold divided by estimates sent that week. Skipped when no estimates went out.", close_rate),
    "jobs_completed": ("Jobs completed", "number", "Jobs with a completed date that week.", jobs_completed),
    "missed_margin": ("Missed margin jobs", "number", f"Jobs finished that week with a margin under {MARGIN_FLOOR}%. Jobs with no costs yet are left out.", missed_margin),
    "callbacks": ("Callbacks", "number", "Jobs marked Callback that were created that week.", callbacks),
    "callback_cost": ("Callback cost", "dollar", "What those callbacks cost us.", callback_cost),
}


def compute(key, start, end):
    return MEASURES[key][3](start, end)


def label(key):
    return MEASURES[key][0] if key in MEASURES else key


def lead_sources(days=90, today=None):
    """[(source as typed, count, counts as self-generated)] for jobs created in the last `days`, most common first. Shown before the first push."""
    today = today or timezone.localdate()
    lo, _ = _bounds(today - timedelta(days=days), today)
    counts = {}
    for src in Job.objects.filter(created_at__gte=lo).values_list("lead_source", flat=True):
        name = (src or "").strip() or "(not recorded)"
        counts[name] = counts.get(name, 0) + 1
    return sorted(((n, c, n.casefold() == SELF_SOURCE) for n, c in counts.items()), key=lambda r: (-r[1], r[0].casefold()))
