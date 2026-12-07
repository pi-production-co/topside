"""
r398: who is free, for the Add schedule entry form.

Estimates and inspections are booked with estimators; every other visit with a crew or a subcontractor (plus anyone added by
name). The form shows the week around the chosen day for the people who can be picked, and warns when the chosen time overlaps
something they already have. Nothing is blocked: a short delivery can sit on a busy crew.

No HTML here, so it can be unit-tested.
"""
from datetime import date, datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone

from .models import Crew, Employee, Job, ScheduleEntry, Subcontractor

ESTIMATE_KINDS = (ScheduleEntry.Kind.ESTIMATE, ScheduleEntry.Kind.INSPECTION)
NOT_BUSY = (ScheduleEntry.Status.RAINED_OUT, ScheduleEntry.Status.CANCELLED)
FIELD_ROLES = (Employee.Role.CREW_LEAD, Employee.Role.LABORER, Employee.Role.PROJECT_MANAGER, Employee.Role.SALES)
DAYS = 7


def is_estimate_kind(kind):
    return kind in ESTIMATE_KINDS


def estimators(include=()):
    """Active estimators: anyone with the Sales role, or who is the Estimator on a job. `include` keeps people already on a visit."""
    reps = Job.objects.exclude(sales_rep=None).values("sales_rep_id")
    q = (Q(role=Employee.Role.SALES) | Q(extra_roles__regex=r"(^|,)\s*sales\s*(,|$)") | Q(pk__in=reps)) & Q(active=True)
    return Employee.objects.filter(q | Q(pk__in=list(include))).distinct().order_by("name")


def field_people(include=()):
    """People who can be added to a work visit by name: crew leads, laborers, project managers, estimators and anyone in a crew."""
    in_crews = Crew.objects.filter(active=True).values("members")
    q = (Q(role__in=FIELD_ROLES) | Q(pk__in=in_crews)) & Q(active=True) | Q(pk__in=list(include))
    return Employee.objects.filter(q).distinct().order_by("name")


def _monday(d):
    return d - timedelta(days=d.weekday())


def _busy(start, end, exclude_id=None):
    qs = (ScheduleEntry.objects.exclude(status__in=NOT_BUSY).filter(starts_at__lt=end, ends_at__gt=start)
          .select_related("job__primary_contact", "assigned_crew", "assigned_subcontractor").prefetch_related("employees", "assigned_crew__members"))
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    return list(qs)


def _span(e):
    s, t = timezone.localtime(e.starts_at), timezone.localtime(e.ends_at)
    return s, t


def _clock(dt):
    return dt.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")


def _item(e, day):
    s, t = _span(e)
    whole = s.date() < day or t.date() > day
    label = f"{_clock(s)}-{_clock(t)}" if not whole else "All day"
    return {"id": e.pk, "start": s.isoformat(), "end": t.isoformat(), "time": label, "what": e.get_kind_display(),
            "who": e.job.primary_contact.name if e.job_id else ""}


def _who_has(e):
    """Lane keys this visit takes up: its crew, its sub, its people and the crew's members."""
    keys = set()
    if e.assigned_crew_id:
        keys.add(f"crew:{e.assigned_crew_id}")
        keys.update(f"emp:{m.pk}" for m in e.assigned_crew.members.all())
    if e.assigned_subcontractor_id:
        keys.add(f"sub:{e.assigned_subcontractor_id}")
    keys.update(f"emp:{p.pk}" for p in e.employees.all())
    return keys


def week(day, kind, exclude_id=None, picked=()):
    """{'start', 'days': [iso], 'lanes': [{'key','label','kind','picked','days': {iso: [item]}}]} for the week holding `day`."""
    start = _monday(day)
    days = [start + timedelta(days=i) for i in range(DAYS)]
    tz = timezone.get_current_timezone()
    lo = timezone.make_aware(datetime.combine(days[0], time.min), tz)
    hi = timezone.make_aware(datetime.combine(days[-1] + timedelta(days=1), time.min), tz)
    if is_estimate_kind(kind):
        lanes = [(f"emp:{p.pk}", p.name, "person") for p in estimators(include=[int(k[4:]) for k in picked if k.startswith("emp:")])]
    else:
        lanes = [(f"crew:{c.pk}", c.name, "crew") for c in Crew.objects.filter(active=True).order_by("name")]
        lanes += [(f"sub:{s.pk}", s.company, "sub") for s in Subcontractor.objects.filter(active=True).order_by("company")]
        lanes += [(f"emp:{p.pk}", p.name, "person") for p in Employee.objects.filter(pk__in=[int(k[4:]) for k in picked if k.startswith("emp:")]).order_by("name")]
    out = {key: {"key": key, "label": label, "kind": lk, "picked": key in picked, "days": {d.isoformat(): [] for d in days}} for key, label, lk in lanes}
    for e in _busy(lo, hi, exclude_id):
        s, t = _span(e)
        for key in _who_has(e) & out.keys():
            d = max(s.date(), days[0])
            last = min((t - timedelta(microseconds=1)).date(), days[-1])
            while d <= last:
                out[key]["days"][d.isoformat()].append(_item(e, d))
                d += timedelta(days=1)
    for lane in out.values():
        for items in lane["days"].values():
            items.sort(key=lambda i: i["start"])
    rows = sorted(out.values(), key=lambda r: (not r["picked"], list(out).index(r["key"])))
    return {"start": start.isoformat(), "days": [d.isoformat() for d in days], "today": timezone.localdate().isoformat(), "lanes": rows}


def clashes(entry):
    """Other visits that overlap `entry` for anyone on it (its crew, sub, people, or the crew's members). For the warning after Save.
    r405: an emergency tarp never clashes, and other visits never clash with one: it goes on top of the day."""
    if not (entry.starts_at and entry.ends_at) or entry.kind == ScheduleEntry.Kind.EMERGENCY:
        return []
    mine = _who_has(entry) if entry.pk else set()
    if not mine:
        return []
    return [e for e in _busy(entry.starts_at, entry.ends_at, exclude_id=entry.pk) if _who_has(e) & mine and e.kind != ScheduleEntry.Kind.EMERGENCY]


def bumped(entry):
    """r405: the crew's other visits that an emergency tarp lands on top of (for the note after Save)."""
    if entry.kind != ScheduleEntry.Kind.EMERGENCY or not (entry.starts_at and entry.ends_at and entry.pk):
        return []
    mine = _who_has(entry)
    tz = timezone.get_current_timezone()
    day = timezone.localtime(entry.starts_at).date()
    lo = timezone.make_aware(datetime.combine(day, time.min), tz)
    return [e for e in _busy(lo, lo + timedelta(days=1), exclude_id=entry.pk) if mine and _who_has(e) & mine]


def parse_day(text):
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return timezone.localdate()
