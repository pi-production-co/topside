"""The project timeline pages: one job's Gantt chart (with editing) and the all-jobs Gantt (rules in core/phases.py)."""
import datetime

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import phases
from .models import Job, JobPhase, PhaseTemplate


def _date(raw):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError:
        raise phases.PhaseError("A date was not understood. Use the date picker or year-month-day.")


def _job_for_edit(request, pk):
    if not phases.may_edit(request.user):
        raise PermissionDenied
    return get_object_or_404(Job, pk=pk)


def _back(request, job, anchor="gt-edit"):
    nxt = request.POST.get("next", "")
    if nxt.startswith("/") and not nxt.startswith("//"):
        return HttpResponseRedirect(nxt)
    return HttpResponseRedirect(reverse("job_timeline", args=[job.pk]) + f"#{anchor}")


def timeline_page(request, pk):
    job = get_object_or_404(Job.objects.select_related("primary_contact", "site", "stage"), pk=pk)
    if not phases.may_view(request.user, job):
        raise PermissionDenied
    today = timezone.localdate()
    ph = list(job.phases.all())
    ch = phases.chart(ph, today)
    visits = []
    if ch["rows"]:
        from .models import ScheduleEntry
        lo, total = ch["start"], ch["days"]
        for v in ScheduleEntry.objects.filter(job=job).exclude(status__in=("cancelled", "rained_out")).order_by("starts_at"):
            d = timezone.localtime(v.starts_at).date()
            if lo <= d <= ch["end"]:
                visits.append({"left": round(100 * (d - lo).days / total, 3), "label": f"{v.get_kind_display()} {d:%b} {d.day}", "done": v.status == "done"})
    ctx = {
        **admin.site.each_context(request), "title": "Project timeline", "job": job, "ch": ch, "visits": visits, "today": today,
        "can_edit": phases.may_edit(request.user), "templates": PhaseTemplate.objects.filter(active=True).order_by("-job_type" if job.job_type else "sort_order", "sort_order", "name"),
        "default_start": today, "can_delete": phases.may_edit(request.user) and request.user.has_perm("core.delete_jobphase"), "back_url": reverse("job_overview", args=[job.pk]),
        "label": f"{job.job_number or ''} {job.primary_contact.name}".strip(), "address": job.site.address,
    }
    return render(request, "core/job_timeline.html", ctx)


@require_POST
def phase_add(request, pk):
    job = _job_for_edit(request, pk)
    try:
        phases.add_phase(job, request.POST.get("name"), _date(request.POST.get("start_on")), _date(request.POST.get("end_on")), bool(request.POST.get("milestone")), request.POST.get("notes", ""))
        messages.success(request, "Phase added.")
    except phases.PhaseError as exc:
        messages.error(request, str(exc))
    return _back(request, job)


@require_POST
def phase_template(request, pk):
    job = _job_for_edit(request, pk)
    tpl = PhaseTemplate.objects.filter(pk=request.POST.get("template") or 0).first()
    try:
        if not tpl:
            raise phases.PhaseError("Pick a template first.")
        made = phases.apply_template(job, tpl, _date(request.POST.get("start_on")), bool(request.POST.get("skip_weekends")))
        messages.success(request, f'Added {len(made)} phases from "{tpl.name}". Adjust any dates that need it.')
    except phases.PhaseError as exc:
        messages.error(request, str(exc))
    return _back(request, job)


@require_POST
def phase_save(request, pk):
    if not phases.may_edit(request.user):
        raise PermissionDenied
    p = get_object_or_404(JobPhase.objects.select_related("job"), pk=pk)
    try:
        phases.save_phase(p, request.POST.get("name"), _date(request.POST.get("start_on")), _date(request.POST.get("end_on")), request.POST.get("percent", p.percent), request.POST.get("notes", ""))
        messages.success(request, f'Saved "{p.name}".')
    except phases.PhaseError as exc:
        messages.error(request, str(exc))
    return _back(request, p.job, f"ph-{p.pk}")


@require_POST
def phase_delete(request, pk):
    if not (phases.may_edit(request.user) and request.user.has_perm("core.delete_jobphase")):
        raise PermissionDenied
    p = get_object_or_404(JobPhase.objects.select_related("job"), pk=pk)
    job, name = p.job, p.name
    p.delete()
    messages.success(request, f'Removed "{name}".')
    return _back(request, job)


@require_POST
def phase_push(request, pk):
    if not phases.may_edit(request.user):
        raise PermissionDenied
    p = get_object_or_404(JobPhase.objects.select_related("job"), pk=pk)
    try:
        n = phases.push(p, int(request.POST.get("days") or 0))
        messages.success(request, f"Moved {n} phase{'s' if n != 1 else ''}.")
    except (ValueError, phases.PhaseError) as exc:
        messages.error(request, str(exc) if isinstance(exc, phases.PhaseError) else "Days must be a whole number.")
    return _back(request, p.job)


def gantt_page(request):
    u = request.user
    if not (u.has_perm("core.view_job") or u.has_perm("core.change_job")):
        raise PermissionDenied
    today = timezone.localdate()
    kind = request.GET.get("type", "commercial")
    kind = kind if kind in dict(Job.JobType.choices) else "all"
    finished = request.GET.get("finished") == "1"
    groups = phases.jobs_with_phases(None if kind == "all" else kind, finished, today)
    every = [p for _, ph in groups for p in ph]
    axis = None
    if every:
        first, last = phases.span(every)
        axis = phases._axis(first, last, today, any(p.percent < 100 for p in every))
    sections = []
    for job, ph in groups:
        ch = phases.chart(ph, today, axis)
        f, l = phases.span(ph)
        total = ch["days"]
        sections.append({"job": job, "ch": ch, "left": round(100 * (f - axis[0]).days / total, 3), "width": round(100 * ((l - f).days + 1) / total, 3), "percent": ch["percent"]})
    head = phases.chart(every[:1], today, axis) if every else None
    return render(request, "core/gantt.html", {
        **admin.site.each_context(request), "title": "Project timelines", "sections": sections, "head": head, "kind": kind, "finished": finished,
        "types": [("commercial", "Commercial"), ("all", "All job types")] + [(k, v) for k, v in Job.JobType.choices if k != "commercial"],
    })
