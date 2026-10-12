"""
Numbers for the cards on top of the Estimates list: what is out for an answer, what was won, how often we win.

A job often has Good / Better / Best options of one version. They are alternatives, so a "proposal" is one (job, version);
its value is the biggest option, or the accepted option once the customer picked one. Pure data layer so it can be tested.
"""
from datetime import timedelta

from django.utils import timezone

from .models import Estimate

WIN_RATE_DAYS = 90
TOP_REPS = 6


def _proposals(estimates):
    """{(job_id, version): [estimates]}"""
    out = {}
    for e in estimates:
        out.setdefault((e.job_id, e.version), []).append(e)
    return out


def _value(group, status=None):
    pool = [e for e in group if status is None or e.status == status] or group
    return max(e.total_cents for e in pool)


def _when(e):
    return e.accepted_at or e.updated_at


def _fmt(c):
    return f"${c / 100:,.0f}"


def build(now=None):
    now = timezone.localtime(now or timezone.now())
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    since = now - timedelta(days=WIN_RATE_DAYS)
    rows = list(Estimate.objects.select_related("job__sales_rep").prefetch_related("lines"))
    groups = _proposals(rows)

    sent = draft = 0
    sent_v = draft_v = won_month = won_month_v = won_90 = lost_90 = 0
    won_values = []
    reps = {}
    for g in groups.values():
        statuses = {e.status for e in g}
        job = g[0].job
        rep = job.sales_rep.name if job.sales_rep_id else "Nobody assigned"
        r = reps.setdefault(rep, {"rep": rep, "out": 0, "out_v": 0, "won": 0, "won_v": 0})
        if "accepted" in statuses:
            acc = [e for e in g if e.status == "accepted"]
            when = max(_when(e) for e in acc)
            v = _value(g, "accepted")
            won_values.append(v)
            if when >= since:
                won_90 += 1
            if when >= month_start:
                won_month += 1
                won_month_v += v
                r["won"] += 1
                r["won_v"] += v
        elif "sent" in statuses:
            sent += 1
            v = _value(g, "sent")
            sent_v += v
            r["out"] += 1
            r["out_v"] += v
        elif "declined" in statuses:
            if max(_when(e) for e in g) >= since:
                lost_90 += 1
        elif "draft" in statuses:
            draft += 1
            draft_v += _value(g, "draft")
    decided = won_90 + lost_90
    win_rate = round(100 * won_90 / decided) if decided else None
    avg = round(sum(won_values) / len(won_values)) if won_values else None
    rep_rows = sorted((r for r in reps.values() if r["out"] or r["won"]), key=lambda r: (-r["won_v"], -r["out_v"], r["rep"]))[:TOP_REPS]
    for r in rep_rows:
        r["out_dollars"], r["won_dollars"] = _fmt(r["out_v"]), _fmt(r["won_v"])
    return {
        "out": {"n": sent, "value": _fmt(sent_v)}, "draft": {"n": draft, "value": _fmt(draft_v)},
        "won_month": {"n": won_month, "value": _fmt(won_month_v), "month": month_start.strftime("%B")},
        "win_rate": win_rate, "win_decided": decided, "win_days": WIN_RATE_DAYS,
        "avg_won": _fmt(avg) if avg is not None else None, "reps": rep_rows, "any": bool(rows),
    }
