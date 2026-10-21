"""
Inspections (r173): a phone-friendly walk around the roof, one card per area with a condition and notes (typed or dictated), an overall
summary, and a printable report. The rules live here; pages are in core/inspection_views.py. No HTML in here, so it can be unit-tested.
"""
import secrets

from django.db import transaction
from django.utils import timezone

from . import myday, photos
from .models import Inspection, InspectionArea

DEFAULT_AREAS = ["Roof surface", "Ridge and hips", "Valleys", "Flashing and chimneys", "Vents and penetrations", "Gutters and drainage",
                 "Soffit and fascia", "Decking and attic", "Interior ceilings and walls", "Other"]
MAX_AREAS = 40
CONDITIONS = [c for c, _ in InspectionArea.Condition.choices]
SEVERITY = {"": -1, "na": -1, "good": 0, "fair": 1, "poor": 2, "damaged": 3}


class InspectionError(Exception):
    """A change that is not allowed. The message is shown as-is."""


def may_view(user, job):
    return bool(user.has_perm("core.view_inspection") or user.has_perm("core.change_inspection") or photos.works_on(user, job))


def may_edit(user, job):
    return bool(user.has_perm("core.change_inspection") or user.has_perm("core.add_inspection") or photos.works_on(user, job))


def may_list(user):
    return bool(user.has_perm("core.view_inspection") or user.has_perm("core.change_inspection"))


def _clean(text, limit):
    return "\n".join(line.rstrip() for line in (text or "").strip().splitlines())[:limit]


@transaction.atomic
def start(job, user):
    """A new inspection with the usual areas ready to fill in."""
    emp = myday.employee_for(user)
    insp = Inspection.objects.create(job=job, inspector=emp, created_by=user if getattr(user, "pk", None) else None, scheduled_for=timezone.now())
    InspectionArea.objects.bulk_create([InspectionArea(inspection=insp, name=n, sort_order=i) for i, n in enumerate(DEFAULT_AREAS)])
    return insp


def save_summary(insp, findings, damage_notes):
    insp.findings = _clean(findings, 8000)
    insp.damage_notes = _clean(damage_notes, 8000)
    insp.save(update_fields=["findings", "damage_notes", "updated_at"])
    return insp


def save_area(area, condition=None, notes=None, name=None):
    if condition is not None:
        if condition not in CONDITIONS + [""]:
            raise InspectionError("Pick one of the condition choices.")
        area.condition = condition
    if notes is not None:
        area.notes = _clean(notes, 8000)
    if name is not None:
        name = " ".join(name.split())[:120]
        if not name:
            raise InspectionError("Give the area a name.")
        area.name = name
    area.save(update_fields=["condition", "notes", "name", "updated_at"])
    return area


def add_area(insp, name):
    name = " ".join((name or "").split())[:120]
    if not name:
        raise InspectionError("Give the area a name.")
    if insp.areas.count() >= MAX_AREAS:
        raise InspectionError(f"An inspection holds up to {MAX_AREAS} areas.")
    last = insp.areas.order_by("-sort_order").values_list("sort_order", flat=True).first()
    return InspectionArea.objects.create(inspection=insp, name=name, sort_order=(last or 0) + 1)


def set_complete(insp, done):
    insp.completed_at = timezone.now() if done else None
    insp.save(update_fields=["completed_at", "updated_at"])
    return insp


def progress(insp):
    areas = list(insp.areas.all())
    rated = sum(1 for a in areas if a.condition)
    return {"total": len(areas), "rated": rated}


def worst(insp):
    """The most serious condition marked on any area: ('', None) when nothing is rated."""
    top = max(((SEVERITY.get(a.condition, -1), a.condition) for a in insp.areas.all()), default=(-1, ""))
    return top[1] if top[0] >= 0 else ""


def for_job(job):
    return list(job.inspections.select_related("inspector").prefetch_related("areas").order_by("-created_at"))


def recent(open_only=False, limit=100):
    qs = Inspection.objects.select_related("job__primary_contact", "job__site", "inspector").prefetch_related("areas").order_by("-created_at")
    if open_only:
        qs = qs.filter(completed_at__isnull=True)
    return list(qs[:limit])


# ---- the customer's link to the report (r173+) -----------------------------------------
def find(token):
    if not token or len(token) > 64:
        return None
    return Inspection.objects.select_related("job__primary_contact", "job__site", "inspector").filter(share_token=token).first()


def turn_on(insp):
    if not insp.share_token:
        insp.share_token = secrets.token_urlsafe(32)
        insp.save(update_fields=["share_token", "updated_at"])
    return insp.share_token


def new_token(insp):
    insp.share_token = secrets.token_urlsafe(32)
    insp.save(update_fields=["share_token", "updated_at"])
    return insp.share_token


def turn_off(insp):
    insp.share_token = None
    insp.save(update_fields=["share_token", "updated_at"])
