"""Daily work reports (r268): a short note and photos for each day of work, shown in the customer's portal once published.

Staff write them on the job page. Nothing reaches the customer until it is published, and photos are only shown if someone ticked them.
Pure data layer (no HTML); pages are in core/daily_report_views.py, the customer side is in core/portal.py.
"""
from datetime import date

from django.urls import reverse
from django.utils import timezone

from . import send_link
from .models import DailyReport, JobFile, ScheduleEntry, VisitLine

MAX_SUMMARY = 4000


class ReportError(Exception):
    pass


def can_manage(user):
    return user.has_perm("core.change_dailyreport") or user.has_perm("core.add_dailyreport")


def can_view(user):
    return can_manage(user) or user.has_perm("core.view_dailyreport")


def parse_day(raw, today=None):
    today = today or timezone.localdate()
    try:
        d = date.fromisoformat((raw or "").strip())
    except ValueError:
        return today
    return d if d <= today else today


def day_photos(job, day):
    """Pictures from that day: filed under a visit on that date, or taken that day."""
    rows = []
    for f in JobFile.objects.filter(job=job, kind="photo").exclude(thumb="").select_related("visit").order_by("taken_at", "pk"):
        d = timezone.localtime(f.visit.starts_at).date() if f.visit_id else timezone.localtime(f.taken_at or f.created_at).date()
        if d == day:
            rows.append(f)
    return rows


def prefill(job, day):
    """A starting draft from the work items marked done on that day's visits."""
    lines = []
    for v in ScheduleEntry.objects.filter(job=job).exclude(status=ScheduleEntry.Status.CANCELLED):
        if timezone.localtime(v.starts_at).date() == day:
            lines += [f"- {it.text}" for it in VisitLine.objects.filter(visit=v, done=True)]
    return "\n".join(lines)


def visit_on(job, day):
    for v in ScheduleEntry.objects.filter(job=job).exclude(status=ScheduleEntry.Status.CANCELLED).order_by("starts_at"):
        if timezone.localtime(v.starts_at).date() == day:
            return v
    return None


def save(job, user, day, summary, photo_ids, publish=False, now=None):
    """Create or update the report for that day. Photos must belong to this job."""
    now = now or timezone.now()
    summary = (summary or "").strip()[:MAX_SUMMARY]
    ids = {int(i) for i in photo_ids if str(i).isdigit()}
    chosen = list(JobFile.objects.filter(job=job, kind="photo", pk__in=ids)) if ids else []
    if publish and not summary and not chosen:
        raise ReportError("Write a few words or pick at least one photo before publishing.")
    r, _ = DailyReport.objects.get_or_create(job=job, day=day, defaults={"author": user if getattr(user, "pk", None) else None})
    r.summary = summary
    r.visit = visit_on(job, day)
    if publish and not r.published_at:
        r.published_at = now
    r.save()
    r.photos.set(chosen)
    return r


def unpublish(report):
    report.published_at = None
    report.save(update_fields=["published_at", "updated_at"])


def public_rows(job):
    """Published reports, newest first, for the customer."""
    out = []
    for r in DailyReport.objects.filter(job=job, published_at__isnull=False).prefetch_related("photos").order_by("-day", "-id"):
        shots = sorted([p for p in r.photos.all() if p.kind == "photo"], key=lambda p: (p.taken_at or p.created_at, p.pk))
        out.append({"id": r.pk, "day": r.day, "summary": r.summary, "photos": [p.pk for p in shots]})
    return out


def notify(report, request=None):
    """Tell the customer there is a new update: a text if allowed, otherwise an email. Raises ReportError when neither works."""
    from . import branding
    job = report.job
    t = send_link.target("portal", job.pk)
    c = job.primary_contact
    first = c.greeting_name
    company = branding.site_title(request)
    line = f"Hi {first}, there is a new update on your project at {job.site.address}. Open your project page to see what was done today and the photos."
    errors = []
    if c.phone and not c.sms_opt_out:
        try:
            send_link.send_text(t, c.phone, f"{company}: {line}", request)
            report.notified_at = timezone.now()
            report.save(update_fields=["notified_at", "updated_at"])
            return "text"
        except send_link.SendLinkError as e:
            errors.append(str(e))
    if c.email:
        try:
            send_link.send_email(t, c.email, f"Today's update on your project from {company}", f"Hi {first},\n\n{line}", request)
            report.notified_at = timezone.now()
            report.save(update_fields=["notified_at", "updated_at"])
            return "email"
        except send_link.SendLinkError as e:
            errors.append(str(e))
    raise ReportError(errors[0] if errors else "This customer has no phone or email on file.")


def card(user, job):
    if not can_view(user):
        return {"daily": None}
    rows = list(DailyReport.objects.filter(job=job).prefetch_related("photos")[:8])
    return {"daily": {"rows": rows, "can_manage": can_manage(user), "today": timezone.localdate()}}
