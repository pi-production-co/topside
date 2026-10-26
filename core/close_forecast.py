"""
Predicted vs actual (milestone 2, sales CRM): an estimator says how likely a job is to be sold, and the report later compares the guess with what happened.

  - The guess is a percent from LEVELS, kept on the job (the latest one, used to weigh the open pipeline) and as a ClosePrediction row every time it
    changes. Only jobs still open (not sold, not lost) can be guessed on.
  - The accuracy report uses each job's FIRST guess, so raising a guess just before a customer signs cannot flatter anyone. Rows are never edited.
  - A job is sold when it has a sold date and is not in Lost (same rule as the sales report); lost when it is in the Lost stage; otherwise still open.
  - Per estimator: expected sales (the guesses added up) against actual sales, among jobs that have been decided. The open pipeline is weighed
    by the latest guess times the job's value (its contract total, or the best option of its latest sent estimate).
Pure data layer (no HTML) so it can be unit-tested.
"""
from collections import defaultdict
from datetime import datetime, time

from django.utils import timezone

from .models import ClosePrediction, Estimate, Job

LEVELS = (10, 25, 50, 75, 90)
NO_REP = "Nobody assigned"


class GuessError(Exception):
    """Something the person can fix; the message is shown to them."""


def _d(cents):
    return f"${cents / 100:,.0f}"


def state(job):
    """'sold', 'lost' or 'open'."""
    if job.stage.key == "lost":
        return "lost"
    return "sold" if job.sold_at else "open"


def set_guess(job, percent, user=None):
    """Record a guess (a percent from LEVELS) or clear it (None / ''). Returns the percent or None."""
    if state(job) != "open":
        raise GuessError("This job is already " + ("sold" if state(job) == "sold" else "lost") + ", so it can no longer be guessed on.")
    if percent in (None, ""):
        Job.objects.filter(pk=job.pk).update(close_confidence=None, close_confidence_at=None)
        return None
    try:
        p = int(percent)
    except (TypeError, ValueError):
        raise GuessError("Pick one of the percentages.")
    if p not in LEVELS:
        raise GuessError("Pick one of the percentages.")
    now = timezone.now()
    ClosePrediction.objects.create(job=job, percent=p, estimator=job.sales_rep, set_by=user)
    Job.objects.filter(pk=job.pk).update(close_confidence=p, close_confidence_at=now)
    return p


def value_cents(job, best_by_job=None):
    """What the job is worth: the contract total, or the best option of its latest sent estimate."""
    if job.contract_total_cents:
        return job.contract_total_cents
    if best_by_job is not None:
        return best_by_job.get(job.pk, 0)
    sent = [e for e in Estimate.objects.filter(job=job, sent_at__isnull=False).prefetch_related("lines")]
    if not sent:
        return 0
    latest = max(e.version for e in sent)
    return max(e.total_cents for e in sent if e.version == latest)


def _best_values(job_ids):
    out = {}
    latest = {}
    ests = list(Estimate.objects.filter(job_id__in=job_ids, sent_at__isnull=False).prefetch_related("lines"))
    for e in ests:
        latest[e.job_id] = max(latest.get(e.job_id, 0), e.version)
    for e in ests:
        if e.version == latest[e.job_id]:
            out[e.job_id] = max(out.get(e.job_id, 0), e.total_cents)
    return out


def _bounds(start, end):
    tz = timezone.get_current_timezone()
    lo = timezone.make_aware(datetime.combine(start, time.min), tz)
    hi = timezone.make_aware(datetime.combine(end, time.max), tz)
    return lo, hi


def report(start, end):
    """
    {'summary', 'buckets', 'reps', 'pipeline', 'coverage'} for guesses first made between start and end (dates, inclusive).
    The pipeline and the coverage count are about right now, not the period.
    """
    lo, hi = _bounds(start, end)
    first = {}
    for pr in ClosePrediction.objects.filter(created_at__gte=lo, created_at__lte=hi).select_related("job__stage", "estimator", "job__sales_rep").order_by("created_at", "id"):
        first.setdefault(pr.job_id, pr)
    # a job whose first guess was before the period is not part of this period, even if it has later guesses inside it
    earlier = set(ClosePrediction.objects.filter(job_id__in=list(first), created_at__lt=lo).values_list("job_id", flat=True))
    first = {k: v for k, v in first.items() if k not in earlier}

    buckets = {lv: {"level": lv, "n": 0, "resolved": 0, "sold": 0} for lv in LEVELS}
    reps = defaultdict(lambda: {"name": "", "n": 0, "resolved": 0, "sold": 0, "expected": 0.0, "open": 0})
    tot = {"n": 0, "resolved": 0, "sold": 0, "expected": 0.0, "open": 0}
    for pr in first.values():
        st = state(pr.job)
        name = pr.estimator.name if pr.estimator_id else NO_REP
        r = reps[name]
        r["name"] = name
        b = buckets.get(pr.percent)
        for t in (r, tot):
            t["n"] += 1
        if b is not None:
            b["n"] += 1
        if st == "open":
            r["open"] += 1
            tot["open"] += 1
            continue
        for t in (r, tot):
            t["resolved"] += 1
            t["expected"] += pr.percent / 100
            if st == "sold":
                t["sold"] += 1
        if b is not None:
            b["resolved"] += 1
            b["sold"] += st == "sold"

    def fin(t):
        t["expected"] = round(t["expected"], 1)
        t["actual_pct"] = round(100 * t["sold"] / t["resolved"]) if t.get("resolved") else None
        t["expected_pct"] = round(100 * t["expected"] / t["resolved"]) if t.get("resolved") else None
        return t

    for b in buckets.values():
        b["actual_pct"] = round(100 * b["sold"] / b["resolved"]) if b["resolved"] else None
    rep_rows = sorted((fin(r) for r in reps.values()), key=lambda r: (-r["n"], r["name"]))
    fin(tot)

    open_jobs = list(Job.objects.filter(close_confidence__isnull=False, sold_at__isnull=True).exclude(stage__key="lost")
                     .select_related("primary_contact", "site", "sales_rep", "stage").order_by("-close_confidence", "id"))
    vals = _best_values([j.pk for j in open_jobs])
    pipe, weighted, raw = [], 0, 0
    for j in open_jobs:
        v = value_cents(j, vals)
        w = int(v * j.close_confidence / 100)
        weighted += w
        raw += v
        pipe.append({"job": j, "percent": j.close_confidence, "value": v, "weighted": w, "value_fmt": _d(v), "weighted_fmt": _d(w), "estimator": j.sales_rep.name if j.sales_rep_id else NO_REP, "customer": j.primary_contact.name,
                     "address": j.site.address, "stage": j.stage.label, "guessed_at": j.close_confidence_at})
    pipe.sort(key=lambda r: (-r["weighted"], r["job"].pk))
    waiting = Estimate.objects.filter(sent_at__isnull=False, job__close_confidence__isnull=True, job__sold_at__isnull=True).exclude(job__stage__key="lost").exclude(status__in=["accepted", "declined", "no_answer"]).values("job_id").distinct().count()
    return {"summary": tot, "buckets": list(buckets.values()), "reps": rep_rows, "pipeline": pipe, "pipeline_weighted": weighted, "pipeline_raw": raw, "weighted_fmt": _d(weighted), "raw_fmt": _d(raw), "unguessed": waiting}


def card(job, can_edit):
    """What the job overview shows: whether the guess can be changed, and how the first guess turned out."""
    st = state(job)
    first = job.close_predictions.order_by("created_at", "id").first()
    return {"state": st, "can_guess": bool(can_edit and st == "open"), "first": first.percent if first else None, "show": bool(st == "open" or first)}
