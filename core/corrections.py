"""
Time corrections: a crew member asks to fix their hours (a wrong finish time, a forgotten clock-out
that was closed late, or a whole shift they never clocked), and the office approves or denies it.

Nothing changes in the real time entries until the office approves. Approving applies the times and
also approves those hours (the person approving has read exactly what changed).

Rules, all checked when the request is made and again when it is approved:
  * only your own entries, and only ones that started within the last 14 days
  * still clocked in? Clock out first (that closes the entry), then ask for the right time
  * the finish is after the start, the shift is 24 hours or less, nothing in the future
  * the break fits inside the shift
  * it may not overlap another of your entries
  * one waiting request per entry

Pure data layer (no HTML) so it can be unit-tested.
"""
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from .models import Job, TimeCorrection, TimeEntry

WINDOW_DAYS = 14
MAX_SHIFT = timedelta(hours=24)
MAX_BREAK = 240
FUTURE_SLACK = timedelta(minutes=5)
REASON_MAX = 300


class CorrectionError(Exception):
    """Something the person can fix; the message is shown to them."""


def _clock(dt):
    return timezone.localtime(dt).strftime("%I:%M %p").lstrip("0")       # no %-I: Windows


def label(dt):
    d = timezone.localtime(dt)
    return f"{d:%a} {d.month}/{d.day} {_clock(dt)}"


def parse_local(text, what="time"):
    """'2026-10-07T15:30' (as a phone's date-time box sends it) -> an aware datetime in the company's time zone."""
    if not isinstance(text, str) or not text.strip():
        raise CorrectionError(f"Pick the {what}.")
    raw = text.strip().replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return timezone.make_aware(datetime.strptime(raw, fmt), timezone.get_current_timezone())
        except ValueError:
            continue
    raise CorrectionError(f"The {what} was not understood. Pick it again.")


def _break(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_BREAK:
        raise CorrectionError(f"Break must be a whole number of minutes from 0 to {MAX_BREAK}.")
    return value


def _check_order(cin, cout, brk):
    if cout <= cin:
        raise CorrectionError("The finish time has to be after the start time.")
    if cout - cin > MAX_SHIFT:
        raise CorrectionError("A shift can't be longer than 24 hours. If it really was, ask the office.")
    if brk * 60 > (cout - cin).total_seconds():
        raise CorrectionError("That break is longer than the shift.")


def _check_overlap(emp, cin, cout, ignore_entry_id=None):
    clash = TimeEntry.objects.filter(employee=emp, clock_in__lt=cout).exclude(pk=ignore_entry_id)
    clash = clash.filter(clock_out__isnull=True) | clash.filter(clock_out__gt=cin)
    other = clash.select_related("job").order_by("clock_in").first()
    if other:
        end = _clock(other.clock_out) if other.clock_out else "now"
        raise CorrectionError(f"That overlaps your time on {other.where} ({label(other.clock_in)} to {end}).")


def _check_request(emp, cin, cout, brk, now, ignore_entry_id=None):
    _check_order(cin, cout, brk)
    if cout > now + FUTURE_SLACK:
        raise CorrectionError("That finish time is in the future.")
    if cin < now - timedelta(days=WINDOW_DAYS):
        raise CorrectionError(f"That is more than {WINDOW_DAYS} days ago. Ask the office to fix it.")
    _check_overlap(emp, cin, cout, ignore_entry_id)


def _reason(text):
    text = " ".join((text or "").split()) if isinstance(text, str) else ""
    if len(text) < 3:
        raise CorrectionError("Say briefly what happened, so the office can approve it.")
    return text[:REASON_MAX]


def _int(value, what):
    if isinstance(value, bool) or not isinstance(value, int):
        raise CorrectionError(f"Pick the {what}.")
    return value


def request_fix(emp, entry_id, clock_in, clock_out, break_minutes, reason, now=None):
    now = now or timezone.now()
    entry = TimeEntry.objects.select_related("job").filter(pk=_int(entry_id, "time entry to fix"), employee=emp).first()
    if not entry:
        raise CorrectionError("That time entry isn't yours, or it no longer exists. Refresh the page.")
    if entry.clock_out is None:
        raise CorrectionError("You are still clocked in on that. Clock out first, then ask for the right time.")
    cin, cout, brk, why = parse_local(clock_in, "start time"), parse_local(clock_out, "finish time"), _break(break_minutes), _reason(reason)
    def minute(dt):
        return dt.replace(second=0, microsecond=0)
    if cin == minute(entry.clock_in) and cout == minute(entry.clock_out) and brk == entry.break_minutes:
        raise CorrectionError("That is the same as what is already there. Change a time first.")
    _check_request(emp, cin, cout, brk, now, ignore_entry_id=entry.pk)
    if TimeCorrection.objects.filter(time_entry=entry, status=TimeCorrection.Status.PENDING).exists():
        raise CorrectionError("You already have a request waiting on that entry.")
    return TimeCorrection.objects.create(
        employee=emp, time_entry=entry, job=entry.job, clock_in=cin, clock_out=cout, break_minutes=brk, reason=why,
        old_clock_in=entry.clock_in, old_clock_out=entry.clock_out, old_break_minutes=entry.break_minutes,
    )


def request_add(emp, job_id, clock_in, clock_out, break_minutes, reason, now=None):
    now = now or timezone.now()
    job = Job.objects.filter(pk=_int(job_id, "job")).first()
    if not job:
        raise CorrectionError("Pick the job you worked on.")
    cin, cout, brk, why = parse_local(clock_in, "start time"), parse_local(clock_out, "finish time"), _break(break_minutes), _reason(reason)
    _check_request(emp, cin, cout, brk, now)
    dup = TimeCorrection.objects.filter(employee=emp, status=TimeCorrection.Status.PENDING, time_entry__isnull=True, job=job, clock_in=cin, clock_out=cout)
    if dup.exists():
        raise CorrectionError("You already asked for that one.")
    return TimeCorrection.objects.create(employee=emp, job=job, clock_in=cin, clock_out=cout, break_minutes=brk, reason=why)


def withdraw(emp, correction_id):
    c = TimeCorrection.objects.filter(pk=_int(correction_id, "request"), employee=emp).first()
    if not c:
        raise CorrectionError("That request no longer exists. Refresh the page.")
    if c.status != TimeCorrection.Status.PENDING:
        raise CorrectionError(f"That request was already {c.get_status_display().lower()}.")
    c.status = TimeCorrection.Status.WITHDRAWN
    c.save(update_fields=["status", "updated_at"])
    return c


def decide(correction_id, user, decision, note="", now=None):
    """Approve or deny. Approving applies the times to the real time entry (or creates the missing one)."""
    from .myday import employee_for

    now = now or timezone.now()
    if decision not in ("approve", "deny"):
        raise CorrectionError("The request was not understood. Refresh the page and try again.")
    note = " ".join((note or "").split())[:REASON_MAX] if isinstance(note, str) else ""
    with transaction.atomic():
        c = TimeCorrection.objects.select_for_update(of=("self",)).select_related("employee", "time_entry", "job").filter(pk=_int(correction_id, "request")).first()
        if not c:
            raise CorrectionError("That request no longer exists. Refresh the page.")
        if c.status != TimeCorrection.Status.PENDING:
            raise CorrectionError(f"That request was already {c.get_status_display().lower()}. Refresh the page.")
        if decision == "approve":
            _check_order(c.clock_in, c.clock_out, c.break_minutes)
            _check_overlap(c.employee, c.clock_in, c.clock_out, c.time_entry_id)
            approver = employee_for(user)
            if c.time_entry_id:
                entry = c.time_entry
                if entry.clock_out is None:
                    raise CorrectionError(f"{c.employee.name} is clocked in on that entry again. Ask them to clock out first.")
                entry.clock_in, entry.clock_out, entry.break_minutes = c.clock_in, c.clock_out, c.break_minutes
            else:
                entry = TimeEntry(employee=c.employee, job=c.job, clock_in=c.clock_in, clock_out=c.clock_out, break_minutes=c.break_minutes, source=TimeEntry.Source.MANUAL)
            entry.approved_at, entry.approved_by = now, approver
            entry.save()
            c.time_entry, c.status = entry, TimeCorrection.Status.APPROVED
        else:
            c.status = TimeCorrection.Status.DENIED
        c.decided_by, c.decided_at, c.decision_note = user, now, note
        c.save()
    return c


# --------------------------------------------------------------------------
# What the pages show
# --------------------------------------------------------------------------
def pending_count():
    return TimeCorrection.objects.filter(status=TimeCorrection.Status.PENDING).count()


def _hours(h):
    mins = round(float(h) * 60)
    hh, mm = divmod(mins, 60)
    return f"{hh}h {mm:02d}m" if hh else f"{mm}m"


def _card(c):
    delta = float(c.hours - c.old_hours) if c.time_entry_id or c.old_clock_in else float(c.hours)
    return {
        "id": c.pk, "who": c.employee.name, "job": f"{c.job.job_number} - {c.job.primary_contact.name}" if c.job_id else (c.time_entry.get_activity_display() if c.time_entry_id else "Other time"), "reason": c.reason,
        "kind": "fix" if c.old_clock_in else "add", "status": c.status, "status_label": c.get_status_display(),
        "old": f"{label(c.old_clock_in)} to {_clock(c.old_clock_out)}, break {c.old_break_minutes}m ({_hours(c.old_hours)})" if c.old_clock_in else "",
        "new": f"{label(c.clock_in)} to {_clock(c.clock_out)}, break {c.break_minutes}m ({_hours(c.hours)})",
        "change": f"{'+' if delta >= 0 else '-'}{_hours(abs(delta))}", "sent": label(c.created_at),
        "decided": f"{c.decided_by.get_full_name() or c.decided_by.get_username()}, {label(c.decided_at)}" if c.decided_at and c.decided_by_id else (label(c.decided_at) if c.decided_at else ""),
        "note": c.decision_note,
    }


def review_page(history=25):
    base = TimeCorrection.objects.select_related("employee", "job__primary_contact", "decided_by")
    waiting = [_card(c) for c in base.filter(status=TimeCorrection.Status.PENDING).order_by("created_at")]
    done = [_card(c) for c in base.exclude(status=TimeCorrection.Status.PENDING).order_by("-updated_at")[:history]]
    return {"waiting": waiting, "done": done}


def for_my_day(emp, now=None):
    """Closed entries from the last two weeks that can be fixed, and this person's recent requests."""
    now = now or timezone.now()
    lo = now - timedelta(days=WINDOW_DAYS)
    entries = list(TimeEntry.objects.filter(employee=emp, clock_out__isnull=False, clock_in__gte=lo).select_related("job__primary_contact").order_by("-clock_in")[:40])
    pending = set(TimeCorrection.objects.filter(employee=emp, status=TimeCorrection.Status.PENDING, time_entry__in=entries).values_list("time_entry_id", flat=True))

    def iso(dt):
        return timezone.localtime(dt).strftime("%Y-%m-%dT%H:%M")
    fixable = [{
        "id": e.pk, "label": f"{label(e.clock_in)} - {_clock(e.clock_out)} · {e.where}{' ' + e.job.primary_contact.name if e.job_id else ''}",
        "in": iso(e.clock_in), "out": iso(e.clock_out), "brk": e.break_minutes, "pending": e.pk in pending,
    } for e in entries]
    mine = TimeCorrection.objects.filter(employee=emp, created_at__gte=lo).exclude(status=TimeCorrection.Status.WITHDRAWN).select_related("job", "time_entry").order_by("-created_at")[:8]
    requests = [{
        "id": c.pk, "status": c.status, "status_label": c.get_status_display(), "note": c.decision_note, "reason": c.reason,
        "text": f"{label(c.clock_in)} to {_clock(c.clock_out)} on {c.job.job_number if c.job_id else (c.time_entry.get_activity_display() if c.time_entry_id else 'other time')}", "kind": "fix" if c.old_clock_in else "add",
    } for c in mine]
    return {"fixable": fixable, "requests": requests, "now_iso": iso(now), "window": WINDOW_DAYS}
