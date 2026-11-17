"""
The numbers Topside can send to the Ninety scorecards, worked out for one week (Monday to Sunday, the company's time zone).
The names match the rows on the three scorecards (Revised 11, Weekly 9, Revised 6), so a row is matched to its number by title.

Definitions agreed with the office (change them here and in the test file together):
  leads / self_leads          jobs created that week; "self generated" = lead source "Prospect" (the salespeople found it themselves)
  sold_dollars                contract value of jobs sold that week (sold date), not lost ("Sold Jobs Weekly")
  sales_<work type>           the same, for one work type (Re-roof, Repair, General construction)
  revenue_<work type>         money collected that week (payments received, refunds taken off) on jobs of that work type
  scheduled_<work type>       AS OF NOW: jobs of that work type on the calendar with a planned or confirmed tear-off or install visit and no roof visit started yet
  missed_margin               jobs finished that week with a margin under MARGIN_FLOOR percent (no contract or no costs yet: left out)
  callbacks / callback_cost   jobs flagged Callback created that week, and what they cost us
  backlog, ar, ap, cash, scheduled   AS OF the moment of sending (they cannot be rebuilt for an old week):
                              backlog = contract value of sold jobs not lost and not finished, started or not;
                              ar = what customers still owe on sent invoices; ap = what we still owe on open bills;
                              cash = bank account balances in the books

Work type numbers only count jobs that have a work type (Cleanup > Review job types). A measure returns a number, or None when there is
nothing honest to send (it is then skipped, never sent as zero).
Pure data layer (no HTML) so it can be unit-tested.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from .models import Bill, Invoice, Job, Payment, ScheduleEntry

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


WORK = (("reroof", "Re-Roof"), ("repair", "Repair"), ("construction", "General Construction"))


def _by_work(work):
    return Job.objects.filter(work_type=work)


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


def _sold(start, end):
    return _not_lost(Job.objects.filter(sold_at__gte=start, sold_at__lte=end))


def sold_dollars(start, end):
    return _dollars(_sold(start, end).aggregate(t=Sum("contract_total_cents"))["t"])


def sales_for(work):
    def f(start, end):
        return _dollars(_sold(start, end).filter(work_type=work).aggregate(t=Sum("contract_total_cents"))["t"])
    return f


def revenue_for(work):
    def f(start, end):
        q = Payment.objects.filter(received_at__gte=start, received_at__lte=end, invoice__job__work_type=work)
        return _dollars(q.aggregate(t=Sum("amount_cents"))["t"])
    return f


def scheduled_for(work):
    """Jobs of this work type that are on the calendar with a roof visit (tear-off or install) planned or confirmed, and no roof visit started
    or done yet, and not finished or lost. Right now: a queue, not a week."""
    def f(start, end):
        roof = ScheduleEntry.objects.filter(kind__in=("tearoff", "install"))
        planned = roof.filter(status__in=("planned", "confirmed")).values("job_id")
        started = roof.filter(status__in=("in_progress", "done")).values("job_id")
        qs = _not_lost(Job.objects.filter(work_type=work, completed_at__isnull=True, pk__in=planned).exclude(pk__in=started))
        return Decimal(qs.count())
    return f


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


def ar(start, end):
    total = 0
    for inv in Invoice.objects.exclude(status__in=("draft", "void")).prefetch_related("lines", "payments", "credits"):
        total += max(inv.balance_cents, 0)
    return _dollars(total)


def ap(start, end):
    total = 0
    for bill in Bill.objects.exclude(status="void").prefetch_related("lines", "payments"):
        total += max(bill.balance_cents, 0)
    return _dollars(total)


def cash(start, end):
    from . import financials
    ids = financials.cash_ids()
    if not ids:
        return None                                   # no bank account in the books yet: nothing honest to say
    net = financials._net(None, timezone.localdate())
    return _dollars(sum(v for k, v in net.items() if k in ids))


def received(start, end):
    """Money in that week (refunds taken off). Works without the accounting suite."""
    return _dollars(Payment.objects.filter(received_at__gte=start, received_at__lte=end).aggregate(t=Sum("amount_cents"))["t"])


def spent(start, end):
    """Money out that week on jobs: materials ordered and sub payments (in-house pay is kept in QuickBooks). Works without the accounting suite."""
    from . import lite_books
    rep = lite_books.build_range(start, end)
    return _dollars(rep)


def unclassified(start, end):
    """(jobs sold that week, payment dollars received that week) that belong to a job with no work type: they are in no work type row."""
    sold = _sold(start, end).filter(work_type="").count()
    pay = Payment.objects.filter(received_at__gte=start, received_at__lte=end, invoice__job__work_type="").aggregate(t=Sum("amount_cents"))["t"]
    return sold, _dollars(pay)


# key -> (title on the Ninety row, unit it suits, how it is worked out, function, as-of-now only)
MEASURES = {
    "leads": ("New Leads", "number", "Jobs created that week.", leads, False),
    "self_leads": ("New Self Generated Leads", "number", 'New leads whose lead source is "Prospect".', self_leads, False),
    "sold_dollars": ("Sold Jobs Weekly", "dollar", "Contract value of the jobs sold that week (sold date), not lost.", sold_dollars, False),
}
for _k, _name in WORK:
    MEASURES[f"sales_{_k}"] = (f"{_name} Sales", "dollar", f"Contract value of {_name.lower()} jobs sold that week.", sales_for(_k), False)
for _k, _name in WORK:
    MEASURES[f"revenue_{_k}"] = (f"{_name} Revenue", "dollar", f"Money collected that week on {_name.lower()} jobs, refunds taken off.", revenue_for(_k), False)
MEASURES.update({
    "backlog": ("Backlog", "dollar", "Contract value of sold jobs that are not finished (started or not), as of the moment you send.", backlog, True),
    "ar": ("A/R", "dollar", "What customers still owe on sent invoices, as of the moment you send.", ar, True),
    "ap": ("A/P", "dollar", "What we still owe on open bills, as of the moment you send.", ap, True),
    "received": ("Money Received", "dollar", "Payments received that week, refunds taken off.", received, False),
    "spent": ("Job Costs Paid", "dollar", "Materials ordered and subcontractor payments that week (in-house pay is kept in QuickBooks).", spent, False),
    "cash": ("Cash on Hand", "dollar", "Bank account balances in the books, as of the moment you send.", cash, True),
    "scheduled_reroof": ("Re-Roofs Scheduled", "number", "Re-roof jobs on the calendar with a planned tear-off or install visit that has not started yet, as of the moment you send.", scheduled_for("reroof"), True),
    "scheduled_repair": ("Repairs Scheduled", "number", "Repair jobs on the calendar with a planned tear-off or install visit that has not started yet, as of the moment you send.", scheduled_for("repair"), True),
    "missed_margin": ("# Jobs that Missed Margin", "number", f"Jobs finished that week with a margin under {MARGIN_FLOOR}%. Jobs with no costs yet are left out.", missed_margin, False),
    "callbacks": ("# of Callbacks", "number", "Jobs marked Callback that were created that week.", callbacks, False),
    "callback_cost": ("Cost of Callbacks", "dollar", "What those callbacks cost us.", callback_cost, False),
})


def compute(key, start, end):
    return MEASURES[key][3](start, end)


def label(key):
    return MEASURES[key][0] if key in MEASURES else key


def as_of_now(key):
    return bool(MEASURES[key][4])


def _norm(text):
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())


def match_title(title):
    """The measure whose title is the same as a Ninety row's title (capitals, spaces and punctuation ignored), or ''."""
    t = _norm(title)
    for key, (name, *_rest) in MEASURES.items():
        if _norm(name) == t:
            return key
    return ""


def lead_sources(days=90, today=None):
    """[(source as typed, count, counts as self-generated)] for jobs created in the last `days`, most common first. Shown before the first push."""
    today = today or timezone.localdate()
    lo, _ = _bounds(today - timedelta(days=days), today)
    counts = {}
    for src in Job.objects.filter(created_at__gte=lo).values_list("lead_source", flat=True):
        name = (src or "").strip() or "(not recorded)"
        counts[name] = counts.get(name, 0) + 1
    return sorted(((n, c, n.casefold() == SELF_SOURCE) for n, c in counts.items()), key=lambda r: (-r[1], r[0].casefold()))
