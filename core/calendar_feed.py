"""
Calendar feed (.ics): visits show up in the phone's own calendar (Google, Apple, Outlook subscribe by link).

Each login gets one private link (a long random token). Two feeds hang off it:
  - "My schedule": the visits this person is on (same rule as My day: people named on a visit replace the crew);
  - "Everyone's schedule": every visit, only for logins that may change the schedule.
Read-only: nothing here changes the CRM. A person can replace their link at any time, which kills the old one.
The feed holds customer names, addresses and phone numbers, so the link is treated like a password and never logged.
Pure data layer (no HTML) so it can be unit-tested; views are in core/calendar_feed_views.py.
"""
import secrets
from datetime import timedelta, timezone as dt_timezone

from django.db.models import Q
from django.utils import timezone

from . import myday
from .models import CalendarFeed, ScheduleEntry

DAYS_BACK, DAYS_AHEAD = 30, 240
SKIP = ("cancelled",)                       # a cancelled visit just is not in the feed, so the calendar drops it
UNCERTAIN = ("planned",)


def can_use(request):
    """Sidebar rule: anyone with an employee record, or who may see the schedule."""
    return myday.has_employee(request) or request.user.has_perm("core.view_scheduleentry")


def can_see_all(user):
    return user.has_perm("core.change_scheduleentry")


def feed_for(user):
    f = CalendarFeed.objects.filter(user=user).first()
    return f or CalendarFeed.objects.create(user=user, token=secrets.token_urlsafe(32))


def replace_token(user):
    f = feed_for(user)
    f.token = secrets.token_urlsafe(32)
    f.save(update_fields=["token", "updated_at"])
    return f


def by_token(token):
    """The feed for a link, or None. Inactive logins get nothing."""
    f = CalendarFeed.objects.filter(token=token or "").select_related("user").first()
    return f if f and f.user.is_active else None


def _entries(user, everyone, now):
    lo, hi = now - timedelta(days=DAYS_BACK), now + timedelta(days=DAYS_AHEAD)
    qs = (ScheduleEntry.objects.filter(starts_at__lt=hi, ends_at__gte=lo).exclude(status__in=SKIP)
          .select_related("job__primary_contact", "job__site", "assigned_crew__lead", "assigned_subcontractor")
          .prefetch_related("employees", "assigned_crew__members").order_by("starts_at"))
    if everyone:
        return list(qs)
    emp = myday.employee_for(user)
    if not emp:
        return []
    qs = qs.filter(Q(employees=emp) | Q(assigned_crew__members=emp) | Q(assigned_crew__lead=emp)).distinct()
    out = []
    for e in qs:
        named = list(e.employees.all())
        if named and emp.pk not in {p.pk for p in named}:
            continue
        out.append(e)
    return out


def _esc(text):
    return str(text or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")


def _fold(line):
    """Lines longer than 75 bytes are split, continuation lines start with a space (RFC 5545)."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    parts, cur = [], b""
    limit = 75
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > limit:
            parts.append(cur.decode("utf-8"))
            cur, limit = b"", 74
        cur += b
    parts.append(cur.decode("utf-8"))
    return "\r\n ".join(parts)


def _utc(dt):
    return dt.astimezone(dt_timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _who(e):
    people = list(e.employees.all())
    if people:
        return ", ".join(p.name for p in people)
    if e.assigned_subcontractor_id:
        return e.assigned_subcontractor.company
    c = e.assigned_crew
    if c:
        names = ([c.lead.name] if c.lead_id else []) + [m.name for m in sorted(c.members.all(), key=lambda m: m.name.lower()) if m.pk != c.lead_id]
        return f"{c.name}: " + ", ".join(names) if names else c.name
    return ""


def _event(e, host, base_url, everyone):
    job = e.job
    c, site = job.primary_contact, job.site
    place = ", ".join(x for x in (site.address, site.city, f"{site.state} {site.zip_code}".strip()) if x)
    status = "CONFIRMED" if e.status != "planned" else "TENTATIVE"
    desc = [f"Job {job.job_number}", f"Customer: {c.name}" + (f"  {c.phone}" if c.phone else "")]
    if everyone and _who(e):
        desc.append(f"On it: {_who(e)}")
    elif not everyone and e.assigned_crew_id:
        desc.append(f"Crew: {e.assigned_crew.name}")
    desc.append(f"Status: {e.get_status_display()}")
    if base_url:
        desc.append(f"Open in Topside: {base_url}/app/jobs/{job.pk}/overview/")
    summary = f"{e.get_kind_display()}: {c.name}"
    if everyone and _who(e):
        summary += f" ({_who(e)})"
    lines = ["BEGIN:VEVENT", f"UID:visit-{e.pk}@{host}", f"DTSTAMP:{_utc(e.updated_at)}", f"LAST-MODIFIED:{_utc(e.updated_at)}",
             f"DTSTART:{_utc(e.starts_at)}", f"DTEND:{_utc(e.ends_at)}", f"SUMMARY:{_esc(summary)}", f"LOCATION:{_esc(place)}",
             f"DESCRIPTION:{_esc(chr(10).join(desc))}", f"STATUS:{status}", "END:VEVENT"]
    return [_fold(x) for x in lines]


def build(user, everyone=False, now=None, host="topside", base_url="", company=""):
    """The text of the .ics file."""
    now = now or timezone.now()
    name = (company + " - " if company else "") + ("everyone's schedule" if everyone else "my schedule")
    head = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Topside//Schedule//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
            f"X-WR-CALNAME:{_esc(name)}", "X-WR-TIMEZONE:America/Chicago", "REFRESH-INTERVAL;VALUE=DURATION:PT1H", "X-PUBLISHED-TTL:PT1H"]
    lines = [_fold(x) for x in head]
    for e in _entries(user, everyone, now):
        lines += _event(e, host, base_url, everyone)
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def touch(feed, now=None):
    feed.last_fetched_at = now or timezone.now()
    feed.save(update_fields=["last_fetched_at"])
