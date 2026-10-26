"""
Response times (milestone 2, sales CRM): how fast the team gets back to people.

Two clocks, both counted in plain elapsed hours (nights and weekends included, so a late-Friday lead looks slow on Monday; that is the honest customer view):
  1. Lead to first call: a new prospect (website request, phone lead) to the first call logged on it (Log a call). Per person it is assigned to.
  2. Estimate to first follow-up: a proposal (job and version) going out to the first time a person on the team contacted the customer about it
     (a call, text or email logged on the job, a link sent, a reminder sent by hand). Automatic messages never count. The email that sent the estimate
     itself does not count either (anything within 10 minutes of sending is ignored). Per the job's estimator. A proposal the customer answered before
     anyone followed up is counted as "answered by itself" and left out of the times.
Contacts only started being recorded this way in release r215, so proposals sent before it was installed are left out (otherwise they would all look
like "never followed up"). Pure data layer (no HTML) so it can be unit-tested.
"""
from collections import defaultdict
from datetime import datetime, time, timedelta
from statistics import median

from django.db.models import Q
from django.utils import timezone

from .models import Communication, Estimate, Prospect

NO_REP = "Nobody assigned"
GRACE = timedelta(minutes=10)
FAST_LEAD = timedelta(hours=1)
FAST_ESTIMATE = timedelta(days=1)
STALE_ESTIMATE = timedelta(days=1)


def human():
    """Outbound contacts made by a person: staff-logged ones, and any logged call."""
    return Communication.objects.filter(direction="out").filter(Q(by_staff=True) | Q(channel="call"))


def tracking_since():
    """When contacts began to be recorded (set when this release was installed)."""
    from .models import TrackingStart
    return TrackingStart.objects.get_or_create(name="response_times", defaults={"started_at": timezone.now()})[0].started_at


def hours_text(delta):
    if delta is None:
        return "-"
    mins = int(delta.total_seconds() // 60)
    if mins < 60:
        return f"{mins} min"
    hrs, m = divmod(mins, 60)
    if hrs < 24:
        return f"{hrs} h {m:02d} min" if m else f"{hrs} h"
    d, h = divmod(hrs, 24)
    return f"{d} d {h} h" if h else f"{d} d"


def _bounds(start, end):
    tz = timezone.get_current_timezone()
    return timezone.make_aware(datetime.combine(start, time.min), tz), timezone.make_aware(datetime.combine(end, time.max), tz)


def _stats(deltas, fast):
    if not deltas:
        return {"median": None, "average": None, "fast_pct": None, "median_text": "-", "average_text": "-"}
    med = median(deltas)
    avg = sum(deltas, timedelta()) / len(deltas)
    return {"median": med, "average": avg, "fast_pct": round(100 * sum(1 for d in deltas if d <= fast) / len(deltas)),
            "median_text": hours_text(med), "average_text": hours_text(avg)}


def leads(start, end, now=None):
    """{'summary', 'reps', 'waiting'} for prospects that arrived between start and end."""
    now = now or timezone.now()
    lo, hi = _bounds(start, end)
    rows = defaultdict(lambda: {"name": "", "n": 0, "contacted": 0, "never": 0, "deltas": []})
    tot = {"name": "Everyone", "n": 0, "contacted": 0, "never": 0, "deltas": []}
    for p in Prospect.objects.filter(created_at__gte=lo, created_at__lte=hi).select_related("assigned_to"):
        name = p.assigned_to.name if p.assigned_to_id else NO_REP
        for t in (rows[name], tot):
            t["name"] = t["name"] or name
            t["n"] += 1
            if p.first_contact_at:
                t["contacted"] += 1
                t["deltas"].append(max(p.first_contact_at - p.created_at, timedelta(0)))
            else:
                t["never"] += 1
    out = []
    for r in sorted(rows.values(), key=lambda r: (-r["n"], r["name"])):
        out.append({**{k: r[k] for k in ("name", "n", "contacted", "never")}, **_stats(r["deltas"], FAST_LEAD)})
    summary = {**{k: tot[k] for k in ("n", "contacted", "never")}, **_stats(tot["deltas"], FAST_LEAD)}
    waiting = []
    for p in Prospect.objects.filter(first_contact_at__isnull=True, status="new").exclude(created_at__gte=now - timedelta(minutes=1)).select_related("assigned_to").order_by("created_at")[:15]:
        waiting.append({"prospect": p, "age": hours_text(now - p.created_at), "who": p.assigned_to.name if p.assigned_to_id else NO_REP})
    return {"summary": summary, "reps": out, "waiting": waiting}


def _proposals(lo, hi):
    """{(job_id, version): first sent time} for proposals first sent in the window, not imported from QuickBooks."""
    first = {}
    for e in Estimate.objects.filter(sent_at__isnull=False, sent_at__gte=lo, sent_at__lte=hi, source_ref="").select_related("job__sales_rep").order_by("sent_at", "id"):
        key = (e.job_id, e.version)
        if key not in first:
            first[key] = e
    return first


def estimates(start, end, now=None):
    """{'summary', 'reps', 'waiting', 'since'} for proposals first sent between start and end."""
    now = now or timezone.now()
    since = tracking_since()
    lo, hi = _bounds(start, end)
    if since and since > lo:
        lo = since
    props = _proposals(lo, hi)
    touches = defaultdict(list)
    if props:
        for job_id, at in human().filter(job_id__in={k[0] for k in props}).values_list("job_id", "sent_at"):
            touches[job_id].append(at)
    # which proposals were answered, and when (any option of the version)
    answered = defaultdict(lambda: None)
    for e in Estimate.objects.filter(job_id__in={k[0] for k in props}, status__in=["accepted", "declined"]):
        t = e.accepted_at or e.declined_at or e.updated_at
        key = (e.job_id, e.version)
        answered[key] = min(t, answered[key]) if answered[key] else t
    rows = defaultdict(lambda: {"name": "", "n": 0, "followed": 0, "by_itself": 0, "never": 0, "deltas": []})
    tot = {"name": "Everyone", "n": 0, "followed": 0, "by_itself": 0, "never": 0, "deltas": []}
    waiting = []
    for key, e in props.items():
        sent = e.sent_at
        after = sorted(t for t in touches.get(key[0], []) if t > sent + GRACE)
        name = e.job.sales_rep.name if e.job.sales_rep_id else NO_REP
        first_touch = after[0] if after else None
        ans = answered.get(key)
        for t in (rows[name], tot):
            t["name"] = t["name"] or name
            t["n"] += 1
        if ans and (not first_touch or ans < first_touch):
            for t in (rows[name], tot):
                t["by_itself"] += 1
            continue
        if first_touch:
            for t in (rows[name], tot):
                t["followed"] += 1
                t["deltas"].append(first_touch - sent)
        else:
            for t in (rows[name], tot):
                t["never"] += 1
            if now - sent >= STALE_ESTIMATE and e.job.stage.key != "lost":
                waiting.append({"job": e.job, "customer": e.job.primary_contact.name, "who": name, "age": hours_text(now - sent), "sent": sent})
    out = []
    for r in sorted(rows.values(), key=lambda r: (-r["n"], r["name"])):
        out.append({**{k: r[k] for k in ("name", "n", "followed", "by_itself", "never")}, **_stats(r["deltas"], FAST_ESTIMATE)})
    summary = {**{k: tot[k] for k in ("n", "followed", "by_itself", "never")}, **_stats(tot["deltas"], FAST_ESTIMATE)}
    waiting.sort(key=lambda w: w["sent"])
    return {"summary": summary, "reps": out, "waiting": waiting[:15], "since": since}
