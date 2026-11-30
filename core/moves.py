"""
Rules for moving a visit on the schedule board (drag to reschedule).

A move can change the day (shift by N days, keeping wall-clock times and length)
and/or the assignment (crew, subcontractor, individual people, or nobody).
All rules live here, free of HTTP, so they can be tested without a browser.
"""
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from .models import Crew, Employee, ScheduleEntry, Subcontractor
from .schedule import CREWS, NON_BLOCKING, PEOPLE, RAINABLE_STATUSES, WEATHER_KINDS

MAX_SHIFT_DAYS = 400


class MoveError(Exception):
    """A move that is not allowed. The message is shown to the dispatcher as-is."""


def parse_lane(key):
    """'emp:3' -> ('emp', 3); 'attention' -> ('attention', None)."""
    if not key:
        return None, None
    kind, _, ident = key.partition(":")
    if kind in ("attention", "deliveries"):
        return kind, None
    if kind in ("emp", "crew", "sub") and ident.isdigit():
        return kind, int(ident)
    raise MoveError("That lane is not recognized. Refresh the page and try again.")


def shift_datetime(dt, days):
    """Move an aware datetime by whole local days, keeping the wall-clock time (DST safe)."""
    local = timezone.localtime(dt)
    naive = datetime.combine(local.date() + timedelta(days=days), local.time())
    return timezone.make_aware(naive, timezone.get_current_timezone())


def snapshot(entry):
    """Everything a move can change, so it can be undone exactly."""
    return {
        "id": entry.pk,
        "starts_at": entry.starts_at.isoformat(),
        "ends_at": entry.ends_at.isoformat(),
        "assigned_crew": entry.assigned_crew_id,
        "assigned_subcontractor": entry.assigned_subcontractor_id,
        "employees": sorted(entry.employees.values_list("pk", flat=True)),
        "status": entry.status,
    }


CHANGED_SINCE = "This visit has been changed since (moved, reassigned or its status changed), so that can't be undone automatically. Change it by hand instead."


def _after(ids):
    """{id: snapshot} of these visits as saved right after an action, so undo can tell whether anyone changed them since (r366)."""
    return {str(e.pk): snapshot(e) for e in ScheduleEntry.objects.filter(pk__in=ids)}


def _same(now, then):
    """True when a visit still looks the way an undo payload recorded it (times compared as moments, not as text)."""
    try:
        return (datetime.fromisoformat(then["starts_at"]) == datetime.fromisoformat(now["starts_at"])
                and datetime.fromisoformat(then["ends_at"]) == datetime.fromisoformat(now["ends_at"])
                and all(then[k] == now[k] for k in ("assigned_crew", "assigned_subcontractor", "status"))
                and sorted(then["employees"]) == now["employees"])
    except (KeyError, TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Who is working an entry, and what it collides with
# ---------------------------------------------------------------------------
def entry_resources(entry):
    """Set of keys ('emp:1', 'crew:2', 'sub:3') that this visit ties up."""
    people = set(entry.employees.values_list("pk", flat=True))
    if not people and entry.assigned_crew_id:
        crew = entry.assigned_crew
        people = set(crew.members.values_list("pk", flat=True))
        if crew.lead_id:
            people.add(crew.lead_id)
        if not people:
            return {f"crew:{crew.pk}"}
    resources = {f"emp:{p}" for p in people}
    if entry.assigned_subcontractor_id:
        resources.add(f"sub:{entry.assigned_subcontractor_id}")
    return resources


def find_conflicts(entry):
    """Other live visits that overlap this one in time and share a person, crew, or sub."""
    if entry.status in NON_BLOCKING:
        return []
    mine = entry_resources(entry)
    if not mine:
        return []
    overlapping = (
        ScheduleEntry.objects.exclude(pk=entry.pk)
        .exclude(status__in=NON_BLOCKING)
        .filter(starts_at__lt=entry.ends_at, ends_at__gt=entry.starts_at)
        .select_related("job", "assigned_crew", "assigned_subcontractor")
    )
    out = []
    for other in overlapping:
        shared = mine & entry_resources(other)
        if shared:
            out.append((other, shared))
    return out


def _describe_shared(shared):
    names = []
    for key in sorted(shared):
        kind, ident = parse_lane(key)
        if kind == "emp":
            names.append(Employee.objects.get(pk=ident).name)
        elif kind == "crew":
            names.append(Crew.objects.get(pk=ident).name)
        else:
            names.append(Subcontractor.objects.get(pk=ident).company)
    return ", ".join(names[:3]) + (f" +{len(names) - 3} more" if len(names) > 3 else "")


# ---------------------------------------------------------------------------
# Assignment rules
# ---------------------------------------------------------------------------
def _new_assignment(entry, lane_key, from_key, mode, current_emps):
    """Return (crew_id, sub_id, employee_ids) after dropping onto lane_key."""
    kind, ident = parse_lane(lane_key)
    from_kind, from_id = parse_lane(from_key)

    if kind == "attention":
        return None, None, []

    if kind == "deliveries":
        if entry.kind != ScheduleEntry.Kind.DELIVERY:
            raise MoveError("Only material deliveries go in the Deliveries lane. Drop this on a crew, person, or sub, or on Needs assignment to unassign it.")
        return None, None, []

    if kind == "crew":
        if not Crew.objects.filter(pk=ident).exists():
            raise MoveError("That crew no longer exists.")
        return ident, None, []

    if kind == "sub":
        if not Subcontractor.objects.filter(pk=ident).exists():
            raise MoveError("That subcontractor no longer exists.")
        return None, ident, []

    # kind == "emp": dropping onto a person
    if not Employee.objects.filter(pk=ident).exists():
        raise MoveError("That person no longer exists.")

    if from_kind == "emp" and current_emps:
        # Individually assigned people: swap this person for the target.
        if from_id not in current_emps:
            raise MoveError("That person is not individually assigned to this visit. Refresh and try again.")
        people = [p for p in current_emps if p != from_id]
        if ident not in people:
            people.append(ident)
        return entry.assigned_crew_id, entry.assigned_subcontractor_id, people

    belongs_to_crew = entry.assigned_crew_id and not current_emps
    if mode == PEOPLE and belongs_to_crew and from_kind in ("emp", "crew"):
        raise MoveError(
            f"This visit belongs to {entry.assigned_crew.name}, so it can't be moved one person at a time. "
            "Switch to the Crews view to give it to another crew, or edit the visit to assign individuals."
        )
    # From Needs assignment / Deliveries / a sub / (in Crews view) a crew: assign just this person.
    return None, None, [ident]


# ---------------------------------------------------------------------------
# The move itself
# ---------------------------------------------------------------------------
def apply_move(entry, *, delta_days=0, lane_key=None, from_lane_key=None, mode=PEOPLE):
    """
    Move `entry` by delta_days and/or onto lane_key. Returns a dict:
      entry     the visit that now sits in the new place (a copy if it was rained out)
      created   True when a new visit was created (rescheduling a rained-out one)
      warnings  list of human-readable cautions (double-booking, expired insurance)
      summary   one-line description for the toast
      undo      payload for restore()
    Raises MoveError for anything not allowed; nothing is changed in that case.
    """
    mode = mode if mode in (PEOPLE, CREWS) else PEOPLE
    if not isinstance(delta_days, int) or abs(delta_days) > MAX_SHIFT_DAYS:
        raise MoveError("That date is out of range.")

    lane_changed = bool(lane_key) and lane_key != from_lane_key
    current_emps = list(entry.employees.values_list("pk", flat=True))
    before = snapshot(entry)

    if entry.status == ScheduleEntry.Status.RAINED_OUT:
        if entry.rescheduled_to.exclude(status=ScheduleEntry.Status.CANCELLED).exists():
            raise MoveError("This rained-out visit was already rescheduled. Move the new visit instead.")
        if delta_days == 0 and not lane_changed:
            raise MoveError("Drop a rained-out visit on a new day or lane to reschedule it.")
    elif delta_days == 0 and not lane_changed:
        raise MoveError("Nothing to change: it was dropped where it already is.")

    crew_id, sub_id, emp_ids = entry.assigned_crew_id, entry.assigned_subcontractor_id, current_emps
    if lane_changed:
        crew_id, sub_id, emp_ids = _new_assignment(entry, lane_key, from_lane_key, mode, current_emps)

    with transaction.atomic():
        created = entry.status == ScheduleEntry.Status.RAINED_OUT
        if created:
            target = ScheduleEntry(
                job=entry.job,
                kind=entry.kind,
                notes=entry.notes,
                status=ScheduleEntry.Status.PLANNED,
                rescheduled_from=entry,
                starts_at=entry.starts_at,
                ends_at=entry.ends_at,
            )
        else:
            target = entry
        target.starts_at = shift_datetime(entry.starts_at, delta_days)
        target.ends_at = shift_datetime(entry.ends_at, delta_days)
        target.assigned_crew_id = crew_id
        target.assigned_subcontractor_id = sub_id
        target.clean()
        target.save()
        target.employees.set(emp_ids)
        if created:                                    # the work still to do comes along to the new day
            for item in entry.work_items.filter(done=False):
                item.pk = None
                item.visit = target
                item.save()

    # Cautions (the move already happened, like the rest of the admin: warn, don't block).
    warnings = []
    target = ScheduleEntry.objects.select_related("job", "assigned_crew", "assigned_subcontractor").get(pk=target.pk)
    for other, shared in find_conflicts(target):
        warnings.append(f"Double-booked with {other.get_kind_display()} {other.job.job_number} ({_describe_shared(shared)}).")
    sub = target.assigned_subcontractor
    if sub and sub.coi_expires_on and sub.coi_expires_on < timezone.localtime(target.starts_at).date():
        exp = sub.coi_expires_on
        warnings.append(f"{sub.company}'s insurance certificate expires {exp:%b} {exp.day}, {exp.year}, before this visit.")

    day = timezone.localtime(target.starts_at)
    verb = "Rescheduled" if created else "Moved"
    summary = f"{verb} {target.get_kind_display()} {target.job.job_number} to {day:%a} {day.month}/{day.day}"
    if lane_changed:
        summary += f" ({_assignment_label(target)})"
    undo = {**before, "created_id": target.pk if created else None, "after": _after({entry.pk, target.pk})}
    return {"entry": target, "created": created, "warnings": warnings, "summary": summary, "undo": undo}


def _assignment_label(entry):
    if entry.assigned_crew_id:
        return entry.assigned_crew.name
    if entry.assigned_subcontractor_id:
        return entry.assigned_subcontractor.company
    people = [p.name for p in entry.employees.all()]
    return ", ".join(people) if people else "unassigned"


def restore(payload):
    """Undo a move (or a rain-out) from the payload the action returned."""
    if isinstance(payload, dict) and "batch" in payload:
        items = payload["batch"]
        if not isinstance(items, list) or not items:
            raise MoveError("That change can no longer be undone.")
        with transaction.atomic():
            last = None
            for item in items:
                last = _restore_one(item)
        return last
    return _restore_one(payload)


def _restore_one(payload):
    try:
        entry = ScheduleEntry.objects.get(pk=payload["id"])
        starts = datetime.fromisoformat(payload["starts_at"])
        ends = datetime.fromisoformat(payload["ends_at"])
        crew, sub = payload["assigned_crew"], payload["assigned_subcontractor"]
        emps, status = list(payload["employees"]), payload["status"]
    except (KeyError, ValueError, TypeError, ScheduleEntry.DoesNotExist):
        raise MoveError("That change can no longer be undone.")
    if timezone.is_naive(starts) or timezone.is_naive(ends):
        raise MoveError("That change can no longer be undone.")

    with transaction.atomic():
        created_ids = list(payload.get("created_ids") or [])
        if payload.get("created_id"):
            created_ids.append(payload["created_id"])
        # r366: refuse when someone else has moved, reassigned or re-statused the visit (or a copy this action made) since, the way the
        # pipeline's undo already does, instead of quietly putting back the old snapshot over their change. A payload without "after"
        # (one made before this check existed) is restored as before.
        expected = payload.get("after")
        if expected is not None:
            if not isinstance(expected, dict):
                raise MoveError("That change can no longer be undone.")
            try:
                ids = [int(k) for k in expected]
            except (TypeError, ValueError):
                raise MoveError("That change can no longer be undone.")
            current = {str(e.pk): e for e in ScheduleEntry.objects.select_for_update().filter(pk__in=ids)}
            for key, then in expected.items():
                now = current.get(key)
                if now is None:
                    if key == str(entry.pk):
                        raise MoveError("That change can no longer be undone.")
                    continue                                   # a copy this action made is already gone: nothing of anyone's to lose
                if not _same(snapshot(now), then):
                    raise MoveError(CHANGED_SINCE)
        for cid in created_ids:
            copy = ScheduleEntry.objects.filter(pk=cid, job_id=entry.job_id).first()
            if copy:
                copy.delete()
        entry.starts_at, entry.ends_at = starts, ends
        entry.assigned_crew_id, entry.assigned_subcontractor_id = crew, sub
        entry.status = status
        entry.save()
        entry.employees.set(Employee.objects.filter(pk__in=emps))
    return entry


# ---------------------------------------------------------------------------
# Rain-outs
# ---------------------------------------------------------------------------
def _entry_days(entry):
    s = timezone.localtime(entry.starts_at)
    e = timezone.localtime(entry.ends_at)
    first = s.date()
    last = max(first, (e - timedelta(microseconds=1)).date())
    return first, last


def _at(day, t):
    return timezone.make_aware(datetime.combine(day, t), timezone.get_current_timezone())


def _slice_end_time(entry, day):
    """End of the work window for one day of a multi-day visit."""
    s = timezone.localtime(entry.starts_at)
    e = timezone.localtime(entry.ends_at)
    if e.time() > s.time():
        return _at(day, e.time())
    return _at(day, s.time()) + timedelta(hours=8)


def rainable_on(day, entry_ids=None):
    """Visits that a rain day affects: weather-sensitive, still live, touching `day`."""
    qs = ScheduleEntry.objects.filter(
        kind__in=WEATHER_KINDS, status__in=RAINABLE_STATUSES
    ).select_related("job__site", "assigned_crew", "assigned_subcontractor").prefetch_related("employees")
    if entry_ids is not None:
        qs = qs.filter(pk__in=entry_ids)
    out = []
    for entry in qs:
        first, last = _entry_days(entry)
        if first <= day <= last:
            out.append(entry)
    return sorted(out, key=lambda e: e.starts_at)


def describe_rain(entry, day):
    first, last = _entry_days(entry)
    split = first != last
    return {
        "id": entry.pk,
        "label": f"{entry.get_kind_display()} {entry.job.job_number} - {entry.job.site}",
        "split": split,
        "note": (f"only {day:%a} {day.month}/{day.day} is rained out; the other days stay scheduled" if split else ""),
    }


def _copy_for_split(entry, starts, ends, status):
    clone = ScheduleEntry(
        job=entry.job, kind=entry.kind, notes=entry.notes, status=status,
        starts_at=starts, ends_at=ends,
        assigned_crew_id=entry.assigned_crew_id,
        assigned_subcontractor_id=entry.assigned_subcontractor_id,
    )
    clone.save()
    clone.employees.set(list(entry.employees.values_list("pk", flat=True)))
    return clone


def rain_out(day, entry_ids=None):
    """
    Mark every weather-sensitive live visit touching `day` as rained out.
    A multi-day visit is split so only `day` is rained out.
    Returns dict(changed=[entries], created=[entries], summary, undo).
    """
    entries = rainable_on(day, entry_ids)
    if not entries:
        raise MoveError("Nothing to rain out: no weather-sensitive visits are scheduled that day.")
    batch, changed, created = [], [], []
    with transaction.atomic():
        for entry in entries:
            first, last = _entry_days(entry)
            snap = snapshot(entry)
            new_ids = []
            if first == last:
                entry.status = ScheduleEntry.Status.RAINED_OUT
                entry.save()
                changed.append(entry)
            else:
                orig_start, orig_end = entry.starts_at, entry.ends_at
                s_local = timezone.localtime(orig_start)
                day_start = orig_start if day == first else _at(day, s_local.time())
                day_end = orig_end if day == last else _slice_end_time(entry, day)
                after = None
                if day < last:
                    after_start = _at(day + timedelta(days=1), s_local.time())
                    after = _copy_for_split(entry, after_start, orig_end, entry.status)
                    new_ids.append(after.pk)
                if day > first:
                    entry.ends_at = _slice_end_time(entry, day - timedelta(days=1))
                    entry.save()
                    changed.append(entry)
                    rained = _copy_for_split(entry, day_start, day_end, ScheduleEntry.Status.RAINED_OUT)
                    new_ids.append(rained.pk)
                    created.append(rained)
                else:
                    entry.ends_at = day_end
                    entry.status = ScheduleEntry.Status.RAINED_OUT
                    entry.save()
                    changed.append(entry)
                if after:
                    created.append(after)
            snap["created_ids"] = new_ids
            snap["after"] = _after([entry.pk, *new_ids])
            batch.append(snap)
    n = len(entries)
    summary = f"Rained out {n} visit{'s' if n != 1 else ''} on {day:%a} {day.month}/{day.day}"
    return {"entries": entries, "changed": changed, "created": created, "summary": summary, "undo": {"batch": batch}}


# ---------------------------------------------------------------------------
# Quick status changes (Confirm / Start / Done / Cancel / Restore)
# ---------------------------------------------------------------------------
S = ScheduleEntry.Status
# current status -> [(new status, button label, is_danger)]
STATUS_ACTIONS = {
    S.PLANNED: [(S.CONFIRMED, "Confirm", False), (S.IN_PROGRESS, "Start", False), (S.DONE, "Mark done", False), (S.CANCELLED, "Cancel visit", True)],
    S.CONFIRMED: [(S.IN_PROGRESS, "Start", False), (S.DONE, "Mark done", False), (S.PLANNED, "Unconfirm", False), (S.CANCELLED, "Cancel visit", True)],
    S.IN_PROGRESS: [(S.DONE, "Mark done", False), (S.CONFIRMED, "Back to confirmed", False), (S.CANCELLED, "Cancel visit", True)],
    S.DONE: [(S.IN_PROGRESS, "Reopen", False)],
    S.CANCELLED: [(S.PLANNED, "Restore", False)],
    S.RAINED_OUT: [(S.CANCELLED, "Cancel visit", True)],
}


def actions_for_status(status):
    return [{"status": new, "label": label, "danger": danger} for new, label, danger in STATUS_ACTIONS.get(status, [])]


def status_actions(entry):
    return actions_for_status(entry.status)


def set_status(entry, new_status):
    """Change a visit's status if the change is allowed. Returns dict(entry, warnings, summary, undo)."""
    allowed = {new for new, _, _ in STATUS_ACTIONS.get(entry.status, [])}
    if new_status not in allowed:
        if new_status == S.RAINED_OUT:
            raise MoveError("Use the Rain out button to mark a visit rained out, so the day can be split correctly.")
        raise MoveError(f"A {entry.get_status_display().lower()} visit can't be changed to that.")
    before = snapshot(entry)
    entry.status = new_status
    entry.save(update_fields=["status", "updated_at"] if hasattr(entry, "updated_at") else ["status"])
    entry = ScheduleEntry.objects.select_related("job", "assigned_crew", "assigned_subcontractor").get(pk=entry.pk)

    warnings = []
    if new_status in (S.PLANNED, S.CONFIRMED, S.IN_PROGRESS):
        for other, shared in find_conflicts(entry):
            warnings.append(f"Double-booked with {other.get_kind_display()} {other.job.job_number} ({_describe_shared(shared)}).")
    if new_status in (S.CONFIRMED, S.IN_PROGRESS) and not entry_resources(entry):
        if entry.kind != ScheduleEntry.Kind.DELIVERY:
            warnings.append("Nobody is assigned to this visit yet.")
    if new_status == S.DONE and timezone.localtime(entry.starts_at).date() > timezone.localdate():
        warnings.append("This visit is scheduled for a future day.")
    label = dict((n, l) for n, l, _ in [a for v in STATUS_ACTIONS.values() for a in v]).get(new_status, new_status)
    verbs = {S.CONFIRMED: "Confirmed", S.IN_PROGRESS: "Started", S.DONE: "Marked done", S.CANCELLED: "Cancelled", S.PLANNED: "Set to planned"}
    summary = f"{verbs.get(new_status, label)}: {entry.get_kind_display()} {entry.job.job_number}"
    return {"entry": entry, "warnings": warnings, "summary": summary, "undo": {**before, "after": _after([entry.pk])}}
