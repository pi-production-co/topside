"""
"My day": what a crew member sees on their phone - today's visits, what's coming,
and a time clock.

Who is on a visit follows the same rule as the schedule board: people named on
the visit replace the crew; with nobody named, the crew's lead and members are
on it.

Clocking in always names a job (job costs are built from these hours). Clocking in
from a visit card also starts that visit. Nobody can be clocked in twice. An
accidental tap can be undone for 10 minutes.

Pure data layer (no HTML) so it can be unit-tested.
"""
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from urllib.parse import quote_plus

from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from . import corrections, moves
from .models import Job, ScheduleEntry, TimeEntry
from .pipeline import CLOSED_KEYS

SOURCE = TimeEntry.Source.CLOCK
UNDO_WINDOW = timedelta(minutes=10)
MAX_BREAK = 240
LOOKAHEAD_DAYS = 6
OTHER_JOBS = 80
LIVE = ("planned", "confirmed", "in_progress")
CREW_STATUSES = ("in_progress", "done")          # what a crew member may set on their own visit


class ClockError(Exception):
    """Something the person can fix; the message is shown to them."""


# --------------------------------------------------------------------------
# Who is this?
# --------------------------------------------------------------------------
def employee_for(user):
    """The active employee linked to this login, or None."""
    try:
        emp = user.employee
    except (ObjectDoesNotExist, AttributeError):
        return None
    return emp if emp.active else None


def has_employee(request):
    """Sidebar rule: show 'My day' only to people with an employee record."""
    return employee_for(request.user) is not None


def can_see_field(request):
    """Sidebar rule for Field mode: crew with an employee record, or managers who may look at a crew member's page."""
    return has_employee(request) or can_peek(request)


def peek_scope(user):
    """Whose day this login may look at (read-only): None = everyone (managers who can change the schedule), otherwise a set of
    employee ids: the members of the crews this person leads. Empty set = nobody."""
    if user.has_perm("core.change_scheduleentry"):
        return None
    from .models import Crew

    emp = employee_for(user)
    if not emp:
        return set()
    ids = set()
    for crew in Crew.objects.filter(lead=emp, active=True).prefetch_related("members"):
        ids |= {m.pk for m in crew.members.all()}
    ids.discard(emp.pk)
    return ids


def can_peek(request):
    """Sidebar rule: managers may look at anyone's day, and a crew lead at the people in their own crew."""
    scope = peek_scope(request.user)
    return scope is None or bool(scope)


def people_on(entry):
    """Employee ids on a visit: people named replace the crew; otherwise the crew's lead and members."""
    named = {p.pk for p in entry.employees.all()}
    if named:
        return named
    crew = entry.assigned_crew
    if not crew:
        return set()
    ids = {p.pk for p in crew.members.all()}
    if crew.lead_id:
        ids.add(crew.lead_id)
    return ids


def is_mine(emp, entry):
    named = set(entry.employees.values_list("pk", flat=True))
    if named:
        return emp.pk in named
    crew = entry.assigned_crew
    return bool(crew) and (crew.lead_id == emp.pk or crew.members.filter(pk=emp.pk).exists())


# --------------------------------------------------------------------------
# Result shapes
# --------------------------------------------------------------------------
@dataclass
class MyDay:
    name: str
    today: object
    clock: dict
    today_visits: list = field(default_factory=list)
    upcoming: list = field(default_factory=list)
    entries_today: list = field(default_factory=list)
    week: list = field(default_factory=list)
    week_total: str = ""
    today_total: str = ""
    job_groups: list = field(default_factory=list)      # [(group label, [(job id, label)])]
    fix: dict = field(default_factory=dict)             # see corrections.for_my_day
    phases: list = field(default_factory=list)          # project phases this person is assigned to (r174)
    hold_follow_ups: list = field(default_factory=list)  # jobs on hold with a follow-up assigned to this person (see core/job_status.py)


def fmt_hours(hours):
    mins = round(float(hours) * 60)
    h, m = divmod(mins, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _clock_label(dt):
    return timezone.localtime(dt).strftime("%I:%M %p").lstrip("0")      # no %-I: Windows


def _day_bounds(day):
    tz = timezone.get_current_timezone()
    return (timezone.make_aware(datetime.combine(day, time.min), tz),
            timezone.make_aware(datetime.combine(day + timedelta(days=1), time.min), tz))


def job_label(job):
    return f"{job.job_number} - {job.primary_contact.name} - {job.site.address}"


# --------------------------------------------------------------------------
# Visits
# --------------------------------------------------------------------------
def visits_for(emp, lo, hi):
    qs = (
        ScheduleEntry.objects.filter(starts_at__lt=hi, ends_at__gte=lo)
        .filter(Q(employees=emp) | Q(assigned_crew__members=emp) | Q(assigned_crew__lead=emp))
        .select_related("job__primary_contact", "job__site", "assigned_crew__lead")
        .prefetch_related("employees", "assigned_crew__members", "work_items")
        .distinct()
        .order_by("starts_at")
    )
    out = []
    for e in qs:
        named = list(e.employees.all())
        if named and emp.pk not in {p.pk for p in named}:
            continue                                    # a per-visit list replaces the crew
        out.append((e, named))
    out.sort(key=lambda pair: pair[0].kind != ScheduleEntry.Kind.EMERGENCY)      # r405: an emergency tarp comes first on the day
    return out


def _teammates(emp, entry, named):
    people = list(named)
    if not people and entry.assigned_crew:
        people = sorted(entry.assigned_crew.members.all(), key=lambda m: m.name.lower())
        if entry.assigned_crew.lead:
            people.append(entry.assigned_crew.lead)
    seen, names = set(), []
    for p in people:
        if p.pk != emp.pk and p.pk not in seen:
            seen.add(p.pk)
            names.append(p.name)
    return sorted(names)


def _card(emp, entry, named, today_open):
    job, site = entry.job, entry.job.site
    s, e = timezone.localtime(entry.starts_at), timezone.localtime(entry.ends_at)
    address = ", ".join(x for x in [site.address, site.city, site.state, site.zip_code] if x)
    if site.latitude is not None and site.longitude is not None:
        maps = f"https://www.google.com/maps/search/?api=1&query={site.latitude},{site.longitude}"
    else:
        maps = f"https://www.google.com/maps/search/?api=1&query={quote_plus(address)}"
    phone = job.primary_contact.phone or ""
    from . import checklists, material_lists   # imported here: checklists -> photos -> myday
    return {
        "id": entry.pk, "job_id": job.pk, "job_number": job.job_number, "kind": entry.get_kind_display(), "kind_key": entry.kind,
        "status": entry.status, "status_label": entry.get_status_display(),
        "when": f"{_clock_label(entry.starts_at)} - {_clock_label(entry.ends_at)}" if s.date() == e.date()
                else f"{s:%a} {_clock_label(entry.starts_at)} to {e:%a} {_clock_label(entry.ends_at)}",
        "day": s.date(), "customer": job.primary_contact.name,
        "address": address, "maps_url": maps,
        "phone": phone, "tel": "".join(ch for ch in phone if ch.isdigit() or ch == "+"),
        "items": [{"id": i.pk, "text": i.text, "done": i.done} for i in entry.work_items.all()],
        "checklists": checklists.summaries(job),
        "materials": (lambda s: s if s["exists"] and s["total"] else None)(material_lists.summary(job)),
        "heads_up": job.heads_up, "site_notes": site.notes, "visit_notes": entry.notes, "team": _teammates(emp, entry, named),
        "live": entry.status in LIVE,
        "can_start": entry.status in ("planned", "confirmed"),
        "can_done": entry.status in LIVE,
        "can_clock_in": entry.status in LIVE and today_open,
    }


def search_jobs(q, limit=8):
    """Open jobs matching every word typed, in the job number, customer name or address. For finding a job to clock in on."""
    words = [w for w in (q or "").split() if w][:5]
    if not words or len("".join(words)) < 2:
        return []
    qs = Job.objects.exclude(stage__key__in=CLOSED_KEYS).select_related("primary_contact", "site")
    for w in words:
        qs = qs.filter(Q(job_number__icontains=w) | Q(primary_contact__name__icontains=w) | Q(site__address__icontains=w) | Q(site__city__icontains=w))
    out = []
    for job in qs.order_by("-created_at")[:limit]:
        site = job.site
        address = ", ".join(x for x in [site.address, site.city, site.state, site.zip_code] if x)
        maps = (f"https://www.google.com/maps/search/?api=1&query={site.latitude},{site.longitude}" if site.latitude is not None and site.longitude is not None
                else f"https://www.google.com/maps/search/?api=1&query={quote_plus(address)}")
        out.append({"id": job.pk, "number": job.job_number or f"#{job.pk}", "customer": job.primary_contact.name, "address": address, "maps_url": maps})
    return out


def add_note(emp, user, job_id, body, visit_id=None):
    """A crew member's note on an open job from the field page (r196). Crew roles have no note permission in the office screens, so this one narrow door
    stands in: any open job (the same ones they can find and clock in on), written as them. Returns logs.add_entry's result."""
    from . import logs
    job = Job.objects.exclude(stage__key__in=CLOSED_KEYS).filter(pk=job_id).first() if isinstance(job_id, int) and not isinstance(job_id, bool) else None
    if not job:
        raise ClockError("That job isn't open any more. Refresh the page.")
    try:
        res = logs.add_entry(user, "note", body, job.pk)
    except logs.LogError as exc:
        raise ClockError(str(exc))
    if isinstance(visit_id, int) and not isinstance(visit_id, bool):          # the visit it was written on (an estimate appointment, say)
        visit = ScheduleEntry.objects.filter(pk=visit_id, job=job).first()
        if visit and is_mine(emp, visit):
            res["obj"].visit = visit
            res["obj"].save(update_fields=["visit"])
    return res


# --------------------------------------------------------------------------
# The time clock
# --------------------------------------------------------------------------
def open_entry(emp):
    return TimeEntry.objects.filter(employee=emp, clock_out__isnull=True).select_related("job__primary_contact", "job__site").first()


def _elapsed(entry, now):
    return max((now - entry.clock_in).total_seconds(), 0)


OTHER_ACTIVITIES = ("shop", "travel", "training", "office")


def clock_in(emp, job_id, visit_id=None, now=None, activity="job", geo=None):
    now = now or timezone.now()
    if activity not in ("job",) + OTHER_ACTIVITIES:
        raise ClockError("The request was not understood. Refresh the page and try again.")
    job = None
    if activity == "job":
        job = Job.objects.select_related("primary_contact", "site").filter(pk=job_id).first() if isinstance(job_id, int) and not isinstance(job_id, bool) else None
        if not job:
            raise ClockError("Pick the job you are working on first.")
    current = open_entry(emp)
    if current:
        raise ClockError(f"You are already clocked in on {current.where} since {_clock_label(current.clock_in)}. Clock out first.")
    visit = None
    if job is not None and visit_id not in (None, ""):
        visit = ScheduleEntry.objects.select_related("assigned_crew").filter(pk=visit_id).first() if isinstance(visit_id, int) and not isinstance(visit_id, bool) else None
        if not visit or visit.job_id != job.pk or not is_mine(emp, visit):
            raise ClockError("That visit isn't on your schedule. Refresh the page.")
    try:
        with transaction.atomic():
            entry = TimeEntry.objects.create(employee=emp, job=job, activity=activity, schedule_entry=visit, clock_in=now, source=SOURCE)
    except IntegrityError:
        raise ClockError("You are already clocked in. Refresh the page.")
    from . import geofence
    geofence.apply(entry, "in", geo)                    # r272: record where the phone was; never blocks the punch
    started = False
    if visit and visit.status in ("planned", "confirmed") and timezone.localtime(visit.starts_at).date() <= timezone.localtime(now).date():
        moves.set_status(visit, "in_progress")
        started = True
    return {"entry": entry, "visit": visit, "started_visit": started, "summary": f"Clocked in at {_clock_label(now)} on {entry.where}."}


def office_clock(emp):
    """r372: the dashboard's Clock in / Clock out card for hourly office staff (Employee.uses_time_clock), or None when it should not show.
    -> {"open": the open entry or None, "since": "8:02 AM", "where": "Office"}"""
    if emp is None or not emp.uses_time_clock:
        return None
    entry = open_entry(emp)
    return {"open": entry, "since": _clock_label(entry.clock_in) if entry else "", "where": entry.where if entry else ""}


def clock_out(emp, break_minutes=0, now=None, geo=None):
    now = now or timezone.now()
    if isinstance(break_minutes, bool) or not isinstance(break_minutes, int) or not 0 <= break_minutes <= MAX_BREAK:
        raise ClockError(f"Break must be a whole number of minutes from 0 to {MAX_BREAK}.")
    entry = open_entry(emp)
    if not entry:
        raise ClockError("You are not clocked in.")
    if break_minutes * 60 > _elapsed(entry, now):
        raise ClockError("That break is longer than the time you have been clocked in.")
    entry.clock_out, entry.break_minutes = now, break_minutes
    entry.save()
    from . import geofence
    geofence.apply(entry, "out", geo)
    return {"entry": entry, "summary": f"Clocked out at {_clock_label(now)}: {fmt_hours(entry.hours)} on {entry.where}."}


def undo_clock(emp, kind, entry_id, now=None):
    """Take back a clock in (deletes it) or a clock out (reopens it), only for a few minutes."""
    now = now or timezone.now()
    entry = TimeEntry.objects.filter(pk=entry_id, employee=emp).first() if isinstance(entry_id, int) and not isinstance(entry_id, bool) else None
    if kind not in ("in", "out"):
        raise ClockError("The request was not understood. Refresh the page and try again.")
    if not entry:
        return None                                   # already gone; undoing twice is harmless
    if entry.source != SOURCE:
        raise ClockError("Only entries made on the time clock can be undone here.")
    if kind == "in":
        if entry.clock_out is not None or now - entry.clock_in > UNDO_WINDOW:
            raise ClockError("That clock-in can't be undone any more. Ask the office to fix it.")
        entry.delete()
        return "in"
    if entry.clock_out is None or now - entry.clock_out > UNDO_WINDOW:
        raise ClockError("That clock-out can't be undone any more. Ask the office to fix it.")
    if open_entry(emp):
        raise ClockError("You are clocked in somewhere else already.")
    entry.clock_out, entry.break_minutes = None, 0
    entry.save()
    return "out"


def set_visit_status(emp, visit_id, status):
    """Start or finish your own visit."""
    visit = ScheduleEntry.objects.select_related("job", "assigned_crew").filter(pk=visit_id).first() if isinstance(visit_id, int) and not isinstance(visit_id, bool) else None
    if not visit or not is_mine(emp, visit):
        raise ClockError("That visit isn't on your schedule. Refresh the page.")
    if status not in CREW_STATUSES:
        raise ClockError("You can start or finish a visit here. Ask the office for anything else.")
    try:
        return moves.set_status(visit, status)
    except moves.MoveError as exc:
        raise ClockError(str(exc))


def clocked_in_now():
    """Everyone clocked in right now, for the dashboard."""
    now = timezone.now()
    rows = TimeEntry.objects.filter(clock_out__isnull=True).select_related("employee", "job__primary_contact").order_by("clock_in")
    return [{"name": r.employee.name, "job_id": r.job_id, "job": r.where, "customer": r.job.primary_contact.name if r.job_id else "",
             "since": _clock_label(r.clock_in), "running": fmt_hours(_elapsed(r, now) / 3600)} for r in rows]


# --------------------------------------------------------------------------
# The page
# --------------------------------------------------------------------------
def build_my_day(emp, today=None, now=None):
    now = now or timezone.now()
    today = today or timezone.localdate(now)
    lo, hi = _day_bounds(today)

    current = open_entry(emp)
    clock = {"open": False}
    if current:
        local = timezone.localtime(current.clock_in)
        clock = {
            "open": True, "entry_id": current.pk, "job_id": current.job_id, "job": job_label(current.job) if current.job_id else current.where, "activity": current.activity,
            "since": _clock_label(current.clock_in), "since_iso": current.clock_in.isoformat(),
            "running": fmt_hours(_elapsed(current, now) / 3600), "from_before_today": local.date() < today,
        }

    todays = [_card(emp, e, named, True) for e, named in visits_for(emp, lo, hi) if e.status != "cancelled"]
    upcoming_days = {}
    far = _day_bounds(today + timedelta(days=LOOKAHEAD_DAYS))[1]
    for e, named in visits_for(emp, hi, far):
        if e.status in LIVE:
            c = _card(emp, e, named, False)
            upcoming_days.setdefault(c["day"], []).append(c)
    upcoming = [{"label": f"{d:%A} {d.month}/{d.day}", "visits": v} for d, v in sorted(upcoming_days.items())]

    # hours: this week (Monday on), grouped by the day each entry started
    monday = today - timedelta(days=today.weekday())
    week_lo = _day_bounds(monday)[0]
    entries = list(TimeEntry.objects.filter(employee=emp, clock_in__gte=week_lo, clock_in__lt=_day_bounds(monday + timedelta(days=6))[1]).select_related("job"))
    per_day = {monday + timedelta(days=i): 0.0 for i in range(7)}
    today_rows = []
    for t in entries:
        d = timezone.localtime(t.clock_in).date()
        hrs = float(t.hours) if t.clock_out else _elapsed(t, now) / 3600
        per_day[d] = per_day.get(d, 0.0) + hrs
        if d == today:
            span = f"{_clock_label(t.clock_in)} - {_clock_label(t.clock_out) if t.clock_out else 'now'}"
            today_rows.append({"job": t.where, "span": span, "hours": fmt_hours(hrs), "open": t.clock_out is None, "when": t.clock_in})
    today_rows.sort(key=lambda r: r["when"])
    top = max(per_day.values() or [0]) or 1
    week = [{"label": f"{d:%a}", "hours": fmt_hours(h), "pct": max(round(h / top * 100), 3) if h else 0, "today": d == today} for d, h in sorted(per_day.items())]

    # job picker: jobs on today's visits first, then other open jobs
    seen, first = set(), []
    for c in todays:
        if c["job_id"] not in seen:
            seen.add(c["job_id"])
            first.append((c["job_id"], f"{c['job_number']} - {c['customer']} - {c['address'].split(',')[0]}"))
    others = [(j.pk, job_label(j)) for j in Job.objects.exclude(stage__key__in=CLOSED_KEYS).exclude(pk__in=seen)
              .select_related("primary_contact", "site").order_by("-created_at")[:OTHER_JOBS]]
    groups = [g for g in [("On your schedule today", first), ("Other open jobs", others)] if g[1]]

    phase_cards = _phase_cards(emp, today)
    from . import job_status
    hold_follow_ups = job_status.follow_ups_for(emp, today)

    return MyDay(
        phases=phase_cards,
        name=emp.name, today=today, clock=clock, today_visits=todays, upcoming=upcoming, entries_today=today_rows,
        week=week, week_total=fmt_hours(sum(per_day.values())), today_total=fmt_hours(per_day.get(today, 0.0)), job_groups=groups,
        fix=corrections.for_my_day(emp, now),
        hold_follow_ups=hold_follow_ups,
    )


PHASE_LOOKAHEAD_DAYS = 14


def _phase_cards(emp, today):
    """Unfinished project phases this person is on that run now or start within two weeks."""
    from .models import JobPhase
    qs = (JobPhase.objects.filter(crew=emp, percent__lt=100, end_on__gte=today, start_on__lte=today + timedelta(days=PHASE_LOOKAHEAD_DAYS))
          .select_related("job__primary_contact", "job__site").order_by("start_on", "sort_order"))
    out = []
    for p in qs:
        now_on = p.start_on <= today
        d = lambda x: f"{x:%a} {x.month}/{x.day}"           # noqa: E731
        span = d(p.start_on) if p.milestone or p.start_on == p.end_on else f"{d(p.start_on)} to {d(p.end_on)}"
        out.append({"id": p.pk, "name": p.name, "job_id": p.job_id, "job": f"{p.job.primary_contact.name} - {p.job.site.address.split(',')[0]}", "span": span,
                    "state": "now" if now_on else "soon", "percent": p.percent})
    return out


def crew_overview(today=None, now=None, scope=None):
    """Everyone active (or just the ids in scope), with today's visits and whether they are clocked in. Working people first."""
    from .models import Employee

    now = now or timezone.now()
    today = today or timezone.localdate(now)
    lo, hi = _day_bounds(today)
    visits = (
        ScheduleEntry.objects.filter(starts_at__lt=hi, ends_at__gte=lo, status__in=LIVE)
        .select_related("job__primary_contact", "assigned_crew")
        .prefetch_related("employees", "assigned_crew__members", "work_items")
        .order_by("starts_at")
    )
    per_person = {}
    for v in visits:
        for pid in people_on(v):
            per_person.setdefault(pid, []).append(v)
    open_by_emp = {t.employee_id: t for t in TimeEntry.objects.filter(clock_out__isnull=True).select_related("job")}
    rows = []
    people = Employee.objects.filter(active=True).order_by("name")
    if scope is not None:
        people = people.filter(pk__in=scope)
    for e in people:
        mine = per_person.get(e.pk, [])
        t = open_by_emp.get(e.pk)
        first = mine[0] if mine else None
        rows.append({
            "id": e.pk, "name": e.name, "role": e.get_role_display(), "linked": e.user_id is not None,
            "visit_count": len(mine),
            "next": (f"{_clock_label(first.starts_at)} {first.get_kind_display()} - {first.job.primary_contact.name}" if first else ""),
            "clocked_in": bool(t), "since": _clock_label(t.clock_in) if t else "", "on_job": t.where if t else "",
            "running": fmt_hours(_elapsed(t, now) / 3600) if t else "",
        })
    rows.sort(key=lambda r: (not r["visit_count"] and not r["clocked_in"], r["name"].lower()))
    return rows
