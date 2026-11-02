"""Job kits (r266): one click adds a whole standard package to a job.

A kit (Setup > Job kits) picks existing templates: checklists, task templates, a project timeline (phase template) and a material list.
Applying copies each part to the job. Parts that cannot be added (an empty template, something the job already has) are skipped and
named in the result; the rest still go in. Nothing is overwritten and nothing is added twice.
"""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import checklists, material_lists, phases, tasks
from .models import JobChecklist, JobKit, JobKitUse, JobPhase, Task


class KitError(Exception):
    """A reason the whole kit could not be applied."""


PARTS = (("checklists", "Checklists"), ("tasks", "Tasks"), ("phases", "Project timeline"), ("materials", "Material list"))


def kits_for(job):
    """Active kits, the ones for this job's type first."""
    kits = list(JobKit.objects.filter(active=True).prefetch_related("checklists", "task_templates").select_related("phase_template", "material_template"))
    kits.sort(key=lambda k: (k.job_type != job.job_type, k.sort_order, k.name.lower()))
    return kits


def describe(kit):
    """What a kit contains, in words."""
    bits = []
    n = kit.checklists.count()
    if n:
        bits.append(f"{n} checklist{'s' if n != 1 else ''}")
    n = sum(t.items.count() for t in kit.task_templates.all())
    if n:
        bits.append(f"{n} task{'s' if n != 1 else ''}")
    if kit.phase_template_id:
        bits.append(f"timeline: {kit.phase_template.name}")
    if kit.material_template_id:
        bits.append(f"materials: {kit.material_template.name}")
    return ", ".join(bits) or "nothing yet"


def _tasks_from(job, templates, today, user):
    made = 0
    for tpl in templates:
        by_item = {}
        items = list(tpl.items.all())
        for item in items:
            if Task.objects.filter(job=job, from_item=item).exists():
                continue
            t = Task.objects.create(title=item.title, job=job, assigned_to=tasks._assignee(item, job), due_on=today + timedelta(days=item.days_after), from_item=item,
                                    created_by=user if getattr(user, "pk", None) else None)
            by_item[item.pk] = t
            made += 1
        for item in items:                                              # "only after" links inside the template
            mine, before = by_item.get(item.pk), by_item.get(item.after_id) if item.after_id and item.after_id != item.pk else None
            if mine and before:
                mine.blocked_by.add(before)
    return made


def apply(job, kit, user=None, start_on=None, parts=None):
    """Add the kit's parts to the job. Returns {'added': [text], 'skipped': [text]}. Raises KitError if the kit is switched off or nothing could be added."""
    if not kit.active:
        raise KitError("That kit is switched off.")
    parts = set(parts) if parts is not None else {k for k, _ in PARTS}
    today = timezone.localdate()
    added, skipped = [], []

    def attempt(label, fn):
        try:
            with transaction.atomic():
                result = fn()
        except (checklists.ChecklistError, phases.PhaseError, material_lists.MaterialListError) as exc:
            skipped.append(f"{label}: {exc}")
            return
        if result:
            added.append(result)

    if "checklists" in parts:
        for tpl in kit.checklists.all():
            if JobChecklist.objects.filter(job=job, template=tpl).exists():
                skipped.append(f"Checklist \"{tpl.name}\": the job already has it.")
            else:
                attempt(f"Checklist \"{tpl.name}\"", lambda tpl=tpl: (checklists.add_from_template(job, tpl, user), f"Checklist \"{tpl.name}\"")[1])
    if "tasks" in parts and kit.task_templates.exists():
        n = _tasks_from(job, list(kit.task_templates.prefetch_related("items")), today, user)
        added.append(f"{n} task{'s' if n != 1 else ''}") if n else skipped.append("Tasks: none to add (the job already has them, or the templates are empty).")
    if "phases" in parts and kit.phase_template_id:
        tpl = kit.phase_template
        if JobPhase.objects.filter(job=job, from_item__template=tpl).exists():
            skipped.append(f"Timeline \"{tpl.name}\": the job already has it.")
        else:
            attempt(f"Timeline \"{tpl.name}\"", lambda: f"Timeline \"{tpl.name}\" ({len(phases.apply_template(job, tpl, start_on or today))} phases)")
    if "materials" in parts and kit.material_template_id:
        tpl = kit.material_template
        ml = material_lists.get_list(job)
        if ml and ml.items.exists():
            skipped.append("Material list: the job already has one with items.")
        else:
            attempt("Material list", lambda: f"Material list \"{tpl.name}\" ({material_lists.add_from_template(job, tpl)[1]} items)")
    if not added:
        raise KitError("Nothing was added. " + " ".join(skipped) if skipped else "That kit has nothing in it yet. Add parts under Setup > Job kits.")
    summary = "Added: " + "; ".join(added) + ("." if added else "") + ((" Skipped: " + " ".join(skipped)) if skipped else "")
    JobKitUse.objects.create(job=job, kit=kit, name=kit.name, summary=summary[:2000], applied_by=user if getattr(user, "pk", None) else None)
    return {"added": added, "skipped": skipped}
