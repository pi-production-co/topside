"""Inspection pages: the phone form, its autosave, the printable report and the list (rules in core/inspections.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import branding, inspections as ins, myday, send_link, voice
from .checklist_views import _address
from .estimate_views import _public
from .models import Inspection, InspectionArea, Job


def _load(request, pk, edit=False):
    insp = get_object_or_404(Inspection.objects.select_related("job__primary_contact", "job__site", "inspector"), pk=pk)
    ok = ins.may_edit(request.user, insp.job) if edit else ins.may_view(request.user, insp.job)
    if not ok:
        raise PermissionDenied
    return insp


def _area(request, pk):
    area = get_object_or_404(InspectionArea.objects.select_related("inspection__job"), pk=pk)
    if not ins.may_edit(request.user, area.inspection.job):
        raise PermissionDenied
    return area


def _fail(message, status=400):
    return JsonResponse({"ok": False, "error": message}, status=status)


@require_POST
def inspection_start(request, pk):
    job = get_object_or_404(Job, pk=pk)
    if not ins.may_edit(request.user, job):
        raise PermissionDenied
    insp = ins.start(job, request.user)
    admin.site._registry[Inspection].log_addition(request, insp, [{"added": {}}])
    return HttpResponseRedirect(reverse("inspection_page", args=[insp.pk]))


def inspection_page(request, pk):
    insp = _load(request, pk)
    job = insp.job
    can_edit = ins.may_edit(request.user, job)
    ctx = {
        **admin.site.each_context(request), "title": "Inspection", "insp": insp, "job": job, "areas": list(insp.areas.all()), "can_edit": can_edit,
        "job_label": myday.job_label(job), "address": _address(job), "progress": ins.progress(insp), "conditions": InspectionArea.Condition.choices,
        "voice": voice.cfg(reverse("voice_transcribe")) if can_edit else {"on": False}, "back_url": reverse("job_overview", args=[job.pk]),
        "photos_url": reverse("job_photos", args=[job.pk]), "report_url": reverse("inspection_report", args=[insp.pk]), "uid": request.user.pk,
        "inspector": insp.inspector.name if insp.inspector_id else "", "when": timezone.localtime(insp.completed_at or insp.scheduled_for or insp.created_at),
        "share_url": request.build_absolute_uri(reverse("inspection_public", args=[insp.share_token])) if insp.share_token and can_edit else "",
        "sl": send_link.form_context("inspection", insp, request) if can_edit else None, "next_url": reverse("inspection_page", args=[insp.pk]) + "#in-share",
    }
    return render(request, "core/inspection.html", ctx)


@require_POST
def inspection_save(request, pk):
    insp = _load(request, pk, edit=True)
    ins.save_summary(insp, request.POST.get("findings", insp.findings), request.POST.get("damage_notes", insp.damage_notes))
    return JsonResponse({"ok": True})


@require_POST
def area_save(request, pk):
    area = _area(request, pk)
    try:
        ins.save_area(area, request.POST.get("condition"), request.POST.get("notes"), request.POST.get("name"))
    except ins.InspectionError as exc:
        return _fail(str(exc))
    return JsonResponse({"ok": True, "progress": ins.progress(area.inspection)})


@require_POST
def area_add(request, pk):
    insp = _load(request, pk, edit=True)
    try:
        area = ins.add_area(insp, request.POST.get("name"))
        return HttpResponseRedirect(reverse("inspection_page", args=[insp.pk]) + f"#area-{area.pk}")
    except ins.InspectionError as exc:
        messages.error(request, str(exc))
    return HttpResponseRedirect(reverse("inspection_page", args=[insp.pk]) + "#add-area")


@require_POST
def area_delete(request, pk):
    area = _area(request, pk)
    insp = area.inspection
    area.delete()
    messages.success(request, "Area removed.")
    return HttpResponseRedirect(reverse("inspection_page", args=[insp.pk]))


@require_POST
def inspection_complete(request, pk):
    insp = _load(request, pk, edit=True)
    done = request.POST.get("action") != "reopen"
    ins.set_complete(insp, done)
    admin.site._registry[Inspection].log_change(request, insp, "Inspection marked complete." if done else "Inspection reopened.")
    messages.success(request, "Inspection marked complete. The report is ready to print." if done else "Inspection reopened.")
    return HttpResponseRedirect(reverse("inspection_report", args=[insp.pk]) if done else reverse("inspection_page", args=[insp.pk]))


def _report_ctx(request, insp):
    job = insp.job
    brand = branding.current(request)
    areas = list(insp.areas.all())
    when = timezone.localtime(insp.completed_at or insp.scheduled_for or insp.created_at)
    return {
        "insp": insp, "job": job, "areas": areas, "company": branding.site_title(request), "phone": brand.company_phone, "color": brand.primary_color or branding.STOCK_COLOR,
        "logo": branding._url(brand.logo), "address": _address(job), "customer": job.primary_contact.name, "inspector": insp.inspector.name if insp.inspector_id else "",
        "date_line": f"{when:%B} {when.day}, {when.year}", "worst": ins.worst(insp), "rated": [a for a in areas if a.condition and a.condition != "na"],
        "back_url": reverse("inspection_page", args=[insp.pk]), "photos_url": reverse("photo_report", args=[job.pk]),
    }


def inspection_report(request, pk):
    insp = _load(request, pk)
    return render(request, "core/inspection_report.html", _report_ctx(request, insp))


def inspection_list(request):
    if not ins.may_list(request.user):
        raise PermissionDenied
    only_open = request.GET.get("show") == "open"
    rows = []
    for i in ins.recent(only_open):
        rows.append({"insp": i, "url": reverse("inspection_page", args=[i.pk]), "progress": ins.progress(i), "worst": ins.worst(i), "label": myday.job_label(i.job),
                     "when": timezone.localtime(i.completed_at or i.scheduled_for or i.created_at)})
    can_start = bool(request.user.has_perm("core.add_inspection") or request.user.has_perm("core.change_inspection"))
    q = " ".join(request.GET.get("find", "").split())[:80]
    found = []
    if can_start and q:
        from django.db.models import Q
        jobs = (Job.objects.filter(Q(job_number__icontains=q) | Q(primary_contact__name__icontains=q) | Q(site__address__icontains=q))
                .select_related("primary_contact", "site").order_by("-id")[:12])
        found = [{"job": j, "label": myday.job_label(j), "start_url": reverse("inspection_start", args=[j.pk])} for j in jobs]
    return render(request, "core/inspections.html", {**admin.site.each_context(request), "title": "Inspections", "rows": rows, "only_open": only_open,
                                                      "can_start": can_start, "find": q, "found": found})


@require_POST
def inspection_share(request, pk):
    insp = _load(request, pk, edit=True)
    log = admin.site._registry[Inspection].log_change
    action = request.POST.get("action")
    if action == "on":
        ins.turn_on(insp)
        log(request, insp, "Customer link turned on for the inspection report.")
        messages.success(request, "The customer link is on. Copy it, or send it below.")
    elif action == "new":
        ins.new_token(insp)
        log(request, insp, "Customer link replaced for the inspection report.")
        messages.success(request, "New link made. The old link no longer works.")
    elif action == "off":
        ins.turn_off(insp)
        log(request, insp, "Customer link turned off for the inspection report.")
        messages.success(request, "The customer link is off. It no longer opens.")
    else:
        messages.error(request, "That button was not understood.")
    return HttpResponseRedirect(reverse("inspection_page", args=[insp.pk]) + "#in-share")


@never_cache
@require_http_methods(["GET", "HEAD"])
def inspection_public(request, token):
    """The customer's copy of the report (no login: the long random address is the key)."""
    brand = branding.current(request)
    insp = ins.find(token)
    if insp is None or not insp.completed_at:
        company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
        return _public(request, render(request, "core/inspection_report.html", {"gone": True, "company": company, "phone": brand.company_phone,
                                                                                 "color": brand.primary_color or branding.STOCK_COLOR}, status=404))
    ctx = _report_ctx(request, insp)
    ctx["public"] = True
    return _public(request, render(request, "core/inspection_report.html", ctx))
