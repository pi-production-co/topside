"""
Job checklists: a list of things that must be done on a job (an inspection, a final walkthrough).

The office writes templates under Setup > Checklist templates. Adding one to a job copies it, so
editing the template later never changes a job already started. Crew tick items from their phone
(a photo can be required on an item), the app records who ticked each one and when, and a checklist
can be set to hold a job back from a stage (for example Complete) until it is finished.

No HTML in here, so it can be unit-tested.
"""
from django.db import transaction
from django.utils import timezone

from . import photos
from .models import ChecklistTemplate, JobChecklist, JobChecklistItem


class ChecklistError(Exception):
    """A change that is not allowed. The message is shown to the person as-is."""


# ---- who may do what ------------------------------------------------------------
def can_view(user, job):
    return user.has_perm("core.view_jobchecklist") or user.has_perm("core.change_jobchecklist") or photos.works_on(user, job)


def can_add(user, job):
    return user.has_perm("core.add_jobchecklist") or photos.works_on(user, job)


def can_tick(user, job):
    return user.has_perm("core.change_jobchecklistitem") or photos.works_on(user, job)


def can_delete(user):
    return user.has_perm("core.delete_jobchecklist")


# ---- building and reading -------------------------------------------------------
def templates_for_picker():
    return list(ChecklistTemplate.objects.filter(active=True).prefetch_related("items"))


@transaction.atomic
def add_from_template(job, template, user=None, visit=None):
    if not template.active:
        raise ChecklistError("That checklist is switched off.")
    items = list(template.items.all())
    if not [i for i in items if not i.is_heading]:
        raise ChecklistError("That checklist has no items yet. Add some under Setup > Checklist templates.")
    cl = JobChecklist.objects.create(
        job=job, name=template.name, template=template, must_finish_before=template.must_finish_before,
        visit=visit if visit and visit.job_id == job.pk else None,
        created_by=user if getattr(user, "pk", None) else None,
    )
    JobChecklistItem.objects.bulk_create([JobChecklistItem(checklist=cl, text=i.text, needs_photo=i.needs_photo, is_heading=i.is_heading, required=i.required, sort_order=n) for n, i in enumerate(items)])
    return cl


def progress(cl):
    """Headings don't count. Finished means every Required item is ticked (every item, if none is marked Required)."""
    items = [i for i in cl.items.all() if not i.is_heading]
    done = sum(1 for i in items if i.done)
    must = [i for i in items if i.required] or items
    left = sum(1 for i in must if not i.done)
    return {"done": done, "total": len(items), "left": left, "complete": bool(items) and left == 0}


def summaries(job):
    """One small dict per checklist on a job (for My day and the job overview)."""
    out = []
    for cl in job.checklists.prefetch_related("items").select_related("must_finish_before"):
        p = progress(cl)
        out.append({"id": cl.pk, "name": cl.name, "done": p["done"], "total": p["total"], "complete": p["complete"],
                    "holds": cl.must_finish_before.label if cl.must_finish_before_id and not p["complete"] else ""})
    return out


# ---- ticking --------------------------------------------------------------------
def _recheck(cl, now):
    p = progress(cl)
    want = now if p["complete"] else None
    if bool(cl.completed_at) != bool(want):
        cl.completed_at = want
        cl.save(update_fields=["completed_at", "updated_at"])
    return p


@transaction.atomic
def tick(item, done, user, note=None, now=None):
    """Tick or untick one item. A photo-required item can't be ticked until it has a photo."""
    now = now or timezone.now()
    if item.is_heading:
        raise ChecklistError("That is a section heading, not a task.")
    if done and item.needs_photo and not item.photo_id:
        raise ChecklistError("This one needs a photo first. Tap Add photo.")
    fields = []
    if note is not None:
        item.note = str(note).strip()[:500]
        fields.append("note")
    if item.done != done:
        item.done = done
        item.done_by = user if (done and getattr(user, "pk", None)) else None
        item.done_at = now if done else None
        fields += ["done", "done_by", "done_at"]
    if fields:
        item.save(update_fields=fields)
    return _recheck(item.checklist, now)


@transaction.atomic
def attach_photo(item, user, upload, now=None):
    """Save a picture for this item (it also shows in the job's photos) and remember it on the item."""
    cl = item.checklist
    try:
        photo = photos.save_photo(cl.job, user, upload, caption=f"{cl.name}: {item.text}", visit_id=cl.visit_id, now=now)
    except photos.PhotoError as exc:
        raise ChecklistError(str(exc))
    item.photo = photo
    item.save(update_fields=["photo"])
    return photo


# ---- holding a job back ---------------------------------------------------------
def blockers(job, stage):
    """Unfinished checklists that must be finished before this job may move into `stage`."""
    if not getattr(job, "pk", None) or stage is None:
        return []
    return [cl for cl in JobChecklist.objects.filter(job=job, must_finish_before=stage).prefetch_related("items") if not progress(cl)["complete"]]


def blocker_message(job, stage):
    found = blockers(job, stage)
    if not found:
        return ""
    names = ", ".join(f'"{cl.name}"' for cl in found)
    return f"Finish the checklist {names} before moving {job.job_number or 'this job'} to {stage.label}."
