"""
Numbers for the cards on top of the Estimates list: what is out for an answer, what was won, how often we win.

A job often has Good / Better / Best options of one version. They are alternatives, so a "proposal" is one (job, version);
its value is the biggest option, or the accepted option once the customer picked one. Pure data layer so it can be tested.
"""
from datetime import timedelta

from django.utils import timezone

from .models import Estimate

WIN_RATE_DAYS = 90
TREND_MONTHS = 12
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
    return e.accepted_at or e.declined_at or e.updated_at


def _fmt(c):
    return f"${c / 100:,.0f}"


def _month_key(dt):
    dt = timezone.localtime(dt)
    return (dt.year, dt.month)


def _month_list(now, n=TREND_MONTHS):
    y, m = now.year, now.month
    keys = []
    for _ in range(n):
        keys.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return keys[::-1]


_BUILT = {"key": None, "at": 0.0, "data": None}
BUILT_SECONDS = 60


def _forget_built(**kwargs):
    _BUILT.update(data=None)


def build_cached():
    """build() for the Estimates page. It reads every estimate and every line, so the answer is kept for a minute, and dropped at once when an
    estimate, a line or a job is saved or deleted (so the person who just changed something sees it)."""
    import time
    from django.db.models import Count, Max
    a = Estimate.objects.aggregate(n=Count("pk"), top=Max("pk"))          # also notices rows removed without a save (a restore, a bulk delete)
    key = (timezone.localdate(), a["n"], a["top"])
    if _BUILT["data"] is None or _BUILT["key"] != key or time.time() - _BUILT["at"] > BUILT_SECONDS:
        _BUILT.update(key=key, at=time.time(), data=build())
    return dict(_BUILT["data"])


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
    trend = {k: {"sent_n": 0, "sent_v": 0, "won_n": 0, "won_v": 0} for k in _month_list(now)}
    for g in groups.values():
        went_out = [e for e in g if e.status != "draft" or e.sent_at]
        if went_out:
            k = _month_key(min(e.sent_at or e.created_at for e in went_out))
            if k in trend:
                trend[k]["sent_n"] += 1
                trend[k]["sent_v"] += _value(g)
        acc = [e for e in g if e.status == "accepted"]
        if acc:
            k = _month_key(max(_when(e) for e in acc))
            if k in trend:
                trend[k]["won_n"] += 1
                trend[k]["won_v"] += _value(g, "accepted")
    top = max([t["won_v"] for t in trend.values()] + [1])
    months = []
    for (y, m), t in trend.items():
        months.append({"key": f"{y}-{m:02d}", "label": f"{['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][m - 1]} {y}", "short": ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"][m - 1],
                       **t, "won_dollars": _fmt(t["won_v"]), "sent_dollars": _fmt(t["sent_v"]), "pct": round(80 * t["won_v"] / top), "current": (y, m) == (now.year, now.month)})
    win_rate = round(100 * won_90 / decided) if decided else None
    avg = round(sum(won_values) / len(won_values)) if won_values else None
    rep_rows = sorted((r for r in reps.values() if r["out"] or r["won"]), key=lambda r: (-r["won_v"], -r["out_v"], r["rep"]))[:TOP_REPS]
    for r in rep_rows:
        r["out_dollars"], r["won_dollars"] = _fmt(r["out_v"]), _fmt(r["won_v"])
    return {
        "out": {"n": sent, "value": _fmt(sent_v)}, "draft": {"n": draft, "value": _fmt(draft_v)},
        "won_month": {"key": f"{month_start.year}-{month_start.month:02d}", "n": won_month, "value": _fmt(won_month_v), "month": month_start.strftime("%B")},
        "win_rate": win_rate, "win_decided": decided, "win_days": WIN_RATE_DAYS,
        "avg_won": _fmt(avg) if avg is not None else None, "reps": rep_rows, "months": months, "any": bool(rows),
    }


def trend_csv_rows(now=None):
    """Header plus one row per month, for accounting's spreadsheet."""
    out = [["Month", "Proposals sent", "Value sent", "Proposals won", "Value won"]]
    for m in build(now)["months"]:
        out.append([m["label"], m["sent_n"], f"{m['sent_v'] / 100:.2f}", m["won_n"], f"{m['won_v'] / 100:.2f}"])
    return out


def month_bounds(key):
    """'2026-10' -> (start, end) as aware datetimes, or None if the text is not a month."""
    from datetime import datetime
    try:
        y, m = (int(x) for x in key.split("-"))
        start = datetime(y, m, 1)
        end = datetime(y + (m == 12), m % 12 + 1, 1)
    except (ValueError, AttributeError):
        return None
    tz = timezone.get_current_timezone()
    return timezone.make_aware(start, tz), timezone.make_aware(end, tz)


def _connect():
    from django.db.models.signals import post_delete, post_save
    from .models import EstimateLine, Job
    for model in (Estimate, EstimateLine, Job):
        post_save.connect(_forget_built, sender=model, dispatch_uid=f"estimate_stats_save_{model.__name__}")
        post_delete.connect(_forget_built, sender=model, dispatch_uid=f"estimate_stats_delete_{model.__name__}")


_connect()
