"""
A job's days: its visits in date order, each with the notes, photos and hours filed under it (shown on the job page).

A job that took many days (or came from several Housecall Pro segments, see core/job_merge.py) reads as Day 1, Day 2 ... with what
happened on each. Notes and photos that belong to no particular day are listed last as "Not on a particular day".
Pure data layer (no HTML) so it can be unit-tested.
"""
from decimal import Decimal

from django.utils import timezone

from .job_merge import number_of
from .models import JobFile, Note, ScheduleEntry, TimeEntry, VisitLine

THUMBS = 6
MIN_DAYS = 2                  # a job with a single visit does not need a day-by-day view


def build(job):
    """{"days": [...], "loose": {"notes": [...], "photos": n}} or None when the job has fewer than MIN_DAYS visits."""
    visits = list(ScheduleEntry.objects.filter(job=job).exclude(status=ScheduleEntry.Status.CANCELLED).select_related("assigned_crew", "assigned_subcontractor")
                  .prefetch_related("employees").order_by("starts_at", "pk"))
    if len(visits) < MIN_DAYS:
        return None
    notes, photos, hours, items = {}, {}, {}, {}
    for it in VisitLine.objects.filter(visit__job=job):
        items.setdefault(it.visit_id, []).append(it)
    for n in Note.objects.filter(job=job).select_related("author").order_by("created_at"):
        notes.setdefault(n.visit_id, []).append(n)
    for f in JobFile.objects.filter(job=job, kind="photo").order_by("taken_at", "pk"):
        photos.setdefault(f.visit_id, []).append(f)
    for t in TimeEntry.objects.filter(job=job):
        hours[t.schedule_entry_id] = hours.get(t.schedule_entry_id, Decimal(0)) + t.hours
    days = []
    for i, v in enumerate(visits, 1):
        who = [e.name for e in v.employees.all()]
        if v.assigned_crew_id:
            who.insert(0, v.assigned_crew.name)
        if v.assigned_subcontractor_id:
            who.insert(0, v.assigned_subcontractor.company)
        shots = photos.get(v.pk, [])
        days.append({
            "n": i, "visit": v, "ref": v.hcp_ref, "splittable": bool(v.hcp_ref) and v.hcp_ref != number_of(job), "date": timezone.localtime(v.starts_at).date(), "status": v.get_status_display(),
            "kind": v.get_kind_display(), "who": ", ".join(who), "notes": notes.get(v.pk, []), "photo_count": len(shots),
            "thumbs": [f for f in shots if f.thumb][:THUMBS], "hours": round(hours.get(v.pk, Decimal(0)), 1),
            "items": [{"text": it.text, "done": it.done} for it in items.get(v.pk, [])],
        })
    loose_notes = notes.get(None, [])
    loose_photos = len(photos.get(None, []))
    hours_loose = round(hours.get(None, Decimal(0)), 1)
    return {"days": days, "loose": {"notes": loose_notes, "photos": loose_photos, "hours": hours_loose} if (loose_notes or loose_photos or hours_loose) else None}
