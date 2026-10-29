"""Stalled leads (r248): open leads that nobody has touched for a week and that have no follow-up planned.

"Touched" means a logged call, a call through Topside, a text either way, or an email either way. Only leads that arrived in the last
STALL_WINDOW_DAYS count, so a big imported list does not drown the warning. Pure data layer; used by the dashboard, a Prospects filter and the lead page.
"""
from datetime import timedelta

from django.db.models import Max
from django.utils import timezone

from .models import Prospect

STALL_DAYS = 7
STALL_WINDOW_DAYS = 90


def queryset(now=None, days=STALL_DAYS):
    now = now or timezone.now()
    today = timezone.localdate(now)
    qs = (Prospect.objects.exclude(status__in=(Prospect.Status.NOT_A_FIT, Prospect.Status.CONVERTED, Prospect.Status.QUALIFIED))
          .filter(created_at__gte=now - timedelta(days=STALL_WINDOW_DAYS), created_at__lte=now - timedelta(days=days))
          .exclude(follow_up_on__gte=today))
    return qs


def last_touch(prospect):
    """The most recent time a person or the customer did something on this lead (falls back to when it arrived)."""
    times = [prospect.created_at]
    for rel, field in (("logs", "at"), ("texts", "created_at"), ("emails", "received_at"), ("calls", "started_at")):
        t = getattr(prospect, rel).aggregate(m=Max(field))["m"]
        if t:
            times.append(t)
    return max(times)


def stalled(now=None, days=STALL_DAYS):
    """[Prospect] stalled, longest quiet first. Each gets .quiet_days."""
    now = now or timezone.now()
    out = []
    for p in queryset(now, days).annotate(_l=Max("logs__at"), _t=Max("texts__created_at"), _e=Max("emails__received_at"), _c=Max("calls__started_at")):
        last = max(t for t in (p.created_at, p._l, p._t, p._e, p._c) if t)
        if now - last >= timedelta(days=days):
            p.quiet_days = (now - last).days
            p.last_touch = last
            out.append(p)
    out.sort(key=lambda p: -p.quiet_days)
    return out


def quiet_days(prospect, now=None):
    now = now or timezone.now()
    return (now - last_touch(prospect)).days
