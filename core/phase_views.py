"""The project timeline pages: one job's Gantt chart (with editing) and the all-jobs Gantt (rules in core/phases.py)."""
import datetime

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import branding, job_finder, phases, send_link
from . import timeline_share as share
from .checklist_views import _address
from .estimate_views import _public
from .models import Employee, Job, JobPhase, PhaseTemplate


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
    ph = list(job.phases.prefetch_related("after", "crew"))
    ch = phases.chart(ph, today, extras=True)
    conflicts = phases.crew_conflicts(job)
    for r in ch["rows"]:
        r["conflicts"] = conflicts.get(r["phase"].pk, [])
    can_edit = phases.may_edit(request.user)
    can_share = can_edit and request.user.has_perm("core.change_job")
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
        "can_edit": can_edit, "can_share": can_share, "share_url": share.public_url(job, request) if can_share else "",
        "sl": send_link.form_context("timeline", job, request) if can_share and ch["rows"] else None, "next_url": reverse("job_timeline", args=[job.pk]) + "#gt-share",
        "people": Employee.objects.filter(active=True).order_by("name") if can_edit else [], "conflict_count": len(conflicts), "templates": PhaseTemplate.objects.filter(active=True).order_by("-job_type" if job.job_type else "sort_order", "sort_order", "name"),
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
        if request.POST.get("has_extras"):                      # the edit form also carries who goes first, the crew and the customer switch
            phases.set_after(p, request.POST.getlist("after"))
            phases.set_crew(p, request.POST.getlist("crew"))
            p.customer_visible = bool(request.POST.get("customer_visible"))
            p.save(update_fields=["customer_visible", "updated_at"])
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
    can_start = phases.may_edit(u)
    q = job_finder.clean(request.GET.get("find"))
    found = []
    if can_start and q:
        for f in job_finder.search(q):
            has = f["job"].phases.exists()
            found.append({**f, "url": reverse("job_timeline", args=[f["job"].pk]) + ("" if has else "#gt-edit"), "has": has})
    return render(request, "core/gantt.html", {
        **admin.site.each_context(request), "title": "Project timelines", "sections": sections, "head": head, "kind": kind, "finished": finished,
        "can_start": can_start, "find": q, "found": found,
        "types": [("commercial", "Commercial"), ("all", "All job types")] + [(k, v) for k, v in Job.JobType.choices if k != "commercial"],
    })


@require_POST
def phase_move(request, pk):
    """Drag on the chart. Answers with JSON so the page can reload on success or show the message."""
    if not phases.may_edit(request.user):
        raise PermissionDenied
    p = get_object_or_404(JobPhase.objects.select_related("job"), pk=pk)
    try:
        phases.move(p, request.POST.get("mode", "move"), request.POST.get("days"))
    except phases.PhaseError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse({"ok": True})


@require_POST
def timeline_share(request, pk):
    """Office side of the customer link: turn it on, replace it with a new address, or turn it off."""
    job = _job_for_edit(request, pk)
    if not request.user.has_perm("core.change_job"):
        raise PermissionDenied
    log = admin.site._registry[Job].log_change
    action = request.POST.get("action")
    if action == "on":
        if not job.phases.filter(customer_visible=True).exists():
            messages.error(request, "Add at least one phase that is shown to the customer first.")
        else:
            share.turn_on(job)
            log(request, job, "Customer link turned on for the project timeline.")
            messages.success(request, "The customer link is on. Copy it and send it to the customer.")
    elif action == "new":
        share.new_token(job)
        log(request, job, "Customer link replaced for the project timeline.")
        messages.success(request, "New link made. The old link no longer works.")
    elif action == "off":
        share.turn_off(job)
        log(request, job, "Customer link turned off for the project timeline.")
        messages.success(request, "The customer link is off. It no longer opens.")
    else:
        messages.error(request, "That button was not understood.")
    return HttpResponseRedirect(reverse("job_timeline", args=[job.pk]) + "#gt-share")


@never_cache
@require_http_methods(["GET", "HEAD"])
def timeline_public(request, token):
    """The customer's page (no login: the long random address is the key)."""
    brand = branding.current(request)
    job = share.find(token)
    view = share.public_view(job) if job else None
    if view is None:
        company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
        return _public(request, render(request, "core/timeline_public.html", {"gone": True, "company": company, "phone": brand.company_phone,
                                                                               "color": brand.primary_color or branding.STOCK_COLOR}, status=404))
    today = timezone.localdate()
    site = _address(job)
    ctx = {"gone": False, "company": branding.site_title(request), "phone": brand.company_phone, "color": brand.primary_color or branding.STOCK_COLOR,
           "logo": branding._url(brand.logo), "address": site, "v": view, "date_line": f"{today:%B} {today.day}, {today.year}"}
    return _public(request, render(request, "core/timeline_public.html", ctx))
