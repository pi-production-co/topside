"""
The call queue: who to phone next. One ordered list of open prospects, worked from the top.

Order (within each group, best lead score first unless 'longest waiting' is chosen): people who have never been called (longest wait first), then follow-ups that have come due (oldest first),
then people who went quiet (no follow-up date and nothing for QUIET_DAYS). Only people with a phone number that can be dialled.
Anyone just called leaves the list because Log a call pushes their follow-up to tomorrow.
"""
from datetime import datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone

from . import lead_score, sms
from .models import Employee, Prospect

QUIET_DAYS = 3
SHOWN = 15


def employee_for(user):
    return Employee.objects.filter(user=user, active=True).first() if getattr(user, "pk", None) else None


def _age(then, now):
    secs = max(0, int((now - then).total_seconds()))
    if secs < 3600:
        return f"{max(1, secs // 60)} min"
    if secs < 86400:
        return f"{secs // 3600} h"
    d = secs // 86400
    return f"{d} day" + ("" if d == 1 else "s")


def build(user, scope="mine", now=None, order="score"):
    """{'items': [...], 'total': n, 'no_phone': n}. Each item: prospect, bucket, reason, number."""
    now = now or timezone.now()
    today = timezone.localdate(now)
    qs = Prospect.objects.exclude(status__in=(Prospect.Status.NOT_A_FIT, Prospect.Status.CONVERTED, Prospect.Status.QUALIFIED))
    me = employee_for(user)
    if scope == "mine" and me:
        qs = qs.filter(Q(assigned_to=me) | Q(assigned_to__isnull=True))
    items, no_phone = [], 0
    phones = lead_score.customer_phones()
    for p in qs.select_related("assigned_to"):
        due = bool(p.follow_up_on and p.follow_up_on <= today)
        if not p.first_contact_at:
            bucket, key, why = 0, p.created_at, f"Waiting {_age(p.created_at, now)} since they came in. Never called."
        elif due:
            bucket, key, why = 1, p.follow_up_on, f"Follow-up was due {p.follow_up_on:%b} {p.follow_up_on.day}."
        elif not p.follow_up_on and p.updated_at <= now - timedelta(days=QUIET_DAYS):
            bucket, key, why = 2, p.updated_at, f"Quiet for {_age(p.updated_at, now)}, no follow-up set."
        else:
            continue
        number = sms.normalize(p.phone)
        if not number:
            no_phone += 1
            continue
        sc = lead_score.score(p, now, phones)
        items.append({"prospect": p, "score": sc, "bucket": bucket, "key": key.timestamp() if bucket != 1 else datetime.combine(key, time.min).timestamp(), "reason": why, "number": number})
    if order == "score":
        items.sort(key=lambda i: (i["bucket"], -i["score"]["points"], i["key"], i["prospect"].pk))
    else:
        items.sort(key=lambda i: (i["bucket"], i["key"], i["prospect"].pk))
    return {"items": items, "total": len(items), "no_phone": no_phone}


def today_counts(user, now=None):
    """What this person has done today, for the counter on the call queue: {'dials','talked','logged'}."""
    from .models import CallRecord, LeadLog
    now = now or timezone.now()
    tz = timezone.get_current_timezone()
    lo = timezone.make_aware(datetime.combine(timezone.localdate(now), time.min), tz)
    emp = Employee.objects.filter(user=user).first() if getattr(user, "pk", None) else None
    if not emp:
        return {"dials": 0, "talked": 0, "logged": 0}
    logs = LeadLog.objects.filter(employee=emp, at__gte=lo)
    return {"dials": CallRecord.objects.filter(direction="out", employee=emp, started_at__gte=lo).count(),
            "talked": logs.filter(outcome__in=("reached", "appointment")).count(), "logged": logs.count()}
