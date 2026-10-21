"""
The customer's copy of a project timeline (r172): a private link, no login. Same idea as the estimate, invoice and checklist links:
a long random token in the address, no token means no link, turning it off or making a new one stops the old address at once.

The page is read-only and calm: it shows the phases marked "show to customer", in plain words (planned, in progress, complete), never
"late", never crew names, notes or money. Pure data layer (no HTML) so it can be unit-tested; views are in core/phase_views.py.
"""
import secrets

from django.urls import reverse
from django.utils import timezone

from . import phases
from .models import Job


def find(token):
    if not token or len(token) > 64:
        return None
    return Job.objects.select_related("site", "primary_contact").filter(timeline_token=token).first()


def turn_on(job):
    if not job.timeline_token:
        job.timeline_token = secrets.token_urlsafe(32)
        job.save(update_fields=["timeline_token", "updated_at"])
    return job.timeline_token


def new_token(job):
    job.timeline_token = secrets.token_urlsafe(32)
    job.save(update_fields=["timeline_token", "updated_at"])
    return job.timeline_token


def turn_off(job):
    job.timeline_token = None
    job.save(update_fields=["timeline_token", "updated_at"])


def public_path(job):
    return reverse("timeline_public", args=[job.timeline_token]) if job.timeline_token else ""


def public_url(job, request):
    path = public_path(job)
    return request.build_absolute_uri(path) if path else ""


WORDS = {"done": "Complete", "active": "In progress", "late": "In progress", "behind": "Starting soon", "upcoming": "Planned"}


def public_view(job, today=None):
    """What the customer sees: {'rows': [...], 'percent', 'first', 'last', 'weeks', 'today'} or None when nothing is shared."""
    today = today or timezone.localdate()
    shown = [p for p in job.phases.all() if p.customer_visible]
    if not shown:
        return None
    ch = phases.chart(shown, today)
    rows = []
    for r in ch["rows"]:
        p = r["phase"]
        rows.append({"name": p.name, "milestone": p.milestone, "start": p.start_on, "end": p.end_on, "percent": p.percent, "left": r["left"], "width": r["width"],
                     "state": "done" if r["status"] == "done" else ("active" if r["status"] in ("active", "late") else "planned"), "word": WORDS[r["status"]]})
    first, last = phases.span(shown)
    planned = [p for p in shown]
    return {"rows": rows, "percent": ch["percent"], "first": min(p.start_on for p in planned), "last": max(p.end_on for p in planned), "weeks": ch["weeks"], "today": ch["today"],
            "all_done": all(p.percent >= 100 for p in shown), "span": (first, last)}
