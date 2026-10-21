"""Checklist pages: add one to a job, fill it in on a phone, print it (rules in core/checklists.py)."""
import json

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import branding, checklist_share, checklists, myday, photos, send_link
from .models import ChecklistTemplate, Job, JobChecklist, JobChecklistItem, ScheduleEntry


def _fail(message, status=400):
    return JsonResponse({"ok": False, "error": message}, status=status)


def _log(request, job, text):
    admin.site._registry[Job].log_change(request, job, text)


def _address(job):
    s = job.site
    return ", ".join(x for x in (s.address, s.city, " ".join(x for x in (s.state, s.zip_code) if x)) if x)


def _when(dt):
    if not dt:
        return ""
    t = timezone.localtime(dt)
    return f"{t:%b} {t.day} {t.hour % 12 or 12}:{t:%M} {'AM' if t.hour < 12 else 'PM'}"


def _rows(cl, user):
    out = []
    items = list(cl.items.select_related("done_by", "photo"))
    any_required = any(i.required for i in items if not i.is_heading)   # none marked Required means every item is
    for i in items:
        who = ""
        if i.done_by_id:
            who = i.done_by.get_full_name() or i.done_by.get_username()
        out.append({
            "id": i.pk, "text": i.text, "needs_photo": i.needs_photo, "is_heading": i.is_heading, "required": i.required or not any_required, "done": i.done, "note": i.note, "who": who, "when": _when(i.done_at),
            "photo_thumb": (i.photo.thumb.url if i.photo.thumb else i.photo.file.url) if i.photo_id else "",
            "photo_url": (i.photo.annotated or i.photo.file).url if i.photo_id else "",
        })
    return out


@never_cache
def checklist_page(request, pk):
    cl = get_object_or_404(JobChecklist.objects.select_related("job__site", "job__primary_contact", "must_finish_before"), pk=pk)
    job = cl.job
    if not checklists.can_view(request.user, job):
        raise PermissionDenied
    p = checklists.progress(cl)
    can_tick = checklists.can_tick(request.user, job)
    back = reverse("myday") if (not request.user.has_perm("core.view_job") and not request.user.has_perm("core.change_job")) else reverse("job_overview", args=[job.pk])
    ctx = {
        **admin.site.each_context(request), "title": cl.name, "cl": cl, "job": job, "job_label": myday.job_label(job), "address": _address(job),
        "rows": _rows(cl, request.user), "progress": p, "can_tick": can_tick, "back_url": back,
        "tick_url": reverse("checklist_tick"), "photo_url": reverse("checklist_photo"), "report_url": reverse("checklist_report", args=[cl.pk]),
        "delete_url": reverse("checklist_delete", args=[cl.pk]) if checklists.can_delete(request.user) else "",
        "holds": cl.must_finish_before.label if cl.must_finish_before_id and not p["complete"] else "",
        "can_share": request.user.has_perm("core.change_jobchecklist"),
        "share_url": checklist_share.public_url(cl, request) if cl.share_token else "", "share_post": reverse("checklist_share", args=[cl.pk]),
        "sl": send_link.form_context("checklist", cl, request) if request.user.has_perm("core.change_jobchecklist") else None, "next_url": reverse("checklist_page", args=[cl.pk]) + "#cl-share",
    }
    return render(request, "core/checklist.html", ctx)


@require_POST
def checklist_add(request, job_pk):
    job = get_object_or_404(Job, pk=job_pk)
    if not checklists.can_add(request.user, job):
        raise PermissionDenied
    tpl = ChecklistTemplate.objects.filter(pk=request.POST.get("template") or 0).first()
    visit = ScheduleEntry.objects.filter(pk=request.POST.get("visit") or 0, job=job).first()
    back = request.POST.get("next") or ""
    if not tpl:
        messages.error(request, "Pick a checklist first.")
        return HttpResponseRedirect(back if back.startswith("/") else reverse("job_overview", args=[job.pk]))
    try:
        cl = checklists.add_from_template(job, tpl, request.user, visit)
    except checklists.ChecklistError as exc:
        messages.error(request, str(exc))
        return HttpResponseRedirect(back if back.startswith("/") else reverse("job_overview", args=[job.pk]))
    _log(request, job, f'Added the checklist "{cl.name}".')
    return HttpResponseRedirect(reverse("checklist_page", args=[cl.pk]))


def _item_for(request, item_id):
    item = JobChecklistItem.objects.select_related("checklist__job", "photo").filter(pk=item_id).first() if str(item_id).isdigit() else None
    if not item:
        return None, _fail("That item was not found. Refresh the page.")
    if not checklists.can_tick(request.user, item.checklist.job):
        return None, _fail("That checklist isn't on your schedule.", 403)
    return item, None


@require_POST
def checklist_tick(request):
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("done"), bool):
        return _fail("The request was not understood. Refresh the page and try again.")
    item, err = _item_for(request, data.get("item"))
    if err:
        return err
    try:
        p = checklists.tick(item, data["done"], request.user, note=data.get("note"))
    except checklists.ChecklistError as exc:
        return _fail(str(exc))
    item.refresh_from_db()
    _log(request, item.checklist.job, f'Checklist "{item.checklist.name}": {item.text} - {"done" if item.done else "not done"}.')
    who = (item.done_by.get_full_name() or item.done_by.get_username()) if item.done_by_id else ""
    return JsonResponse({"ok": True, "done": item.done, "who": who, "when": _when(item.done_at), "progress": p})


@require_POST
def checklist_photo(request):
    item, err = _item_for(request, request.POST.get("item"))
    if err:
        return err
    upload = request.FILES.get("photo")
    if not upload:
        return _fail("No picture came through.")
    try:
        photo = checklists.attach_photo(item, request.user, upload)
    except checklists.ChecklistError as exc:
        return _fail(str(exc))
    _log(request, item.checklist.job, f'Checklist "{item.checklist.name}": photo added for {item.text}.')
    return JsonResponse({"ok": True, "thumb": photo.thumb.url if photo.thumb else photo.file.url, "url": (photo.annotated or photo.file).url})


@require_POST
def checklist_delete(request, pk):
    cl = get_object_or_404(JobChecklist.objects.select_related("job"), pk=pk)
    if not checklists.can_delete(request.user):
        raise PermissionDenied
    job = cl.job
    name = cl.name
    cl.delete()
    _log(request, job, f'Removed the checklist "{name}".')
    messages.success(request, f'Removed the checklist "{name}".')
    return HttpResponseRedirect(reverse("job_overview", args=[job.pk]))


@never_cache
def checklist_report(request, pk):
    """A clean printed copy (items, who ticked them and when, photos) to hand to the customer or keep."""
    cl = get_object_or_404(JobChecklist.objects.select_related("job__site", "job__primary_contact"), pk=pk)
    job = cl.job
    if not checklists.can_view(request.user, job):
        raise PermissionDenied
    rows = _rows(cl, request.user)
    if request.GET.get("who", "1") != "1":
        for r in rows:
            r["who"] = ""
    today = timezone.localdate()
    p = checklists.progress(cl)
    return render(request, "core/checklist_report.html", {
        "company": branding.site_title(request), "cl": cl, "job_label": myday.job_label(job), "address": _address(job),
        "customer": job.primary_contact.name, "rows": rows, "progress": p, "show_who": request.GET.get("who", "1") == "1",
        "date_line": f"{today:%B} {today.day}, {today.year}", "finished": _when(cl.completed_at) if p["complete"] else "",
    })
