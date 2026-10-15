"""Pages and endpoints for job photos (see core/photos.py for the rules)."""
import json

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import branding, myday, photos
from .models import Job, JobFile, ScheduleEntry

MAX_FILES_PER_REQUEST = 10


def _job(pk):
    return get_object_or_404(Job.objects.select_related("primary_contact", "site"), pk=pk)


def _photo(pk):
    return get_object_or_404(JobFile.objects.select_related("job", "uploaded_by"), pk=pk, kind=JobFile.Kind.PHOTO)


def _address(job):
    s = job.site
    return ", ".join(x for x in [s.address, s.city, s.state, s.zip_code] if x)


def _fail(msg, status=400):
    return JsonResponse({"ok": False, "error": msg}, status=status)


def gallery(request, pk):
    job = _job(pk)
    if not photos.can_view(request.user, job):
        raise PermissionDenied
    now = timezone.now()
    rows = [photos.photo_dict(p, request.user, now) for p in photos.job_photos(job)]
    visit = request.GET.get("visit", "")
    context = {
        **admin.site.each_context(request),
        "title": "Photos",
        "job": job,
        "job_label": myday.job_label(job),
        "address": _address(job),
        "job_url": reverse("admin:core_job_change", args=[job.pk]) if request.user.has_perm("core.view_job") or request.user.has_perm("core.change_job") else "",
        "back_url": reverse("myday") if myday.employee_for(request.user) and not request.user.has_perm("core.view_job") else "",
        "config": {
            "photos": rows, "videos": [photos.video_dict(v, request.user, now) for v in photos.job_videos(job)],
            "maxVideoBytes": photos.MAX_VIDEO_BYTES, "maxVideoSeconds": photos.MAX_VIDEO_SECONDS, "tags": photos.TAGS, "canAdd": photos.can_add(request.user, job), "job": job.pk,
            "visit": int(visit) if visit.isdigit() else None, "openCamera": request.GET.get("camera") == "1",
            "urls": {
                "upload": reverse("photo_upload"), "uploadVideo": reverse("video_upload"), "deleteVideo": reverse("video_delete", args=[0]), "report": reverse("photo_report", args=[job.pk]),
                "update": reverse("photo_update", args=[0]), "annotate": reverse("photo_annotate", args=[0]),
                "delete": reverse("photo_delete", args=[0]),
            },
        },
    }
    return render(request, "core/photos.html", context)


@require_POST
def upload(request):
    try:
        job = Job.objects.get(pk=int(request.POST.get("job", "")))
    except (ValueError, Job.DoesNotExist):
        return _fail("Pick a job first.")
    if not photos.can_add(request.user, job):
        return _fail("You can't add photos to this job.", 403)
    files = request.FILES.getlist("photo")[:MAX_FILES_PER_REQUEST]
    if not files:
        return _fail("No picture came through.")
    visit = request.POST.get("visit", "")
    saved, errors = [], []
    for f in files:
        try:
            p = photos.save_photo(
                job, request.user, f, tags=request.POST.get("tags", ""), caption=request.POST.get("caption", ""),
                taken_at=request.POST.get("taken_at"), lat=request.POST.get("lat"), lng=request.POST.get("lng"),
                visit_id=int(visit) if visit.isdigit() else None,
            )
            saved.append(photos.photo_dict(p, request.user))
        except photos.PhotoError as e:
            errors.append(str(e))
    if not saved:
        return _fail(errors[0] if errors else "Could not save that picture.")
    return JsonResponse({"ok": True, "photos": saved, "errors": errors})


@require_POST
def upload_video(request):
    try:
        job = Job.objects.get(pk=int(request.POST.get("job", "")))
    except (ValueError, Job.DoesNotExist):
        return _fail("Pick a job first.")
    if not photos.can_add(request.user, job):
        return _fail("You can't add videos to this job.", 403)
    f = request.FILES.get("video")
    if not f:
        return _fail("No video came through.")
    visit = request.POST.get("visit", "")
    try:
        v = photos.save_video(
            job, request.user, f, poster=request.FILES.get("poster"), caption=request.POST.get("caption", ""),
            taken_at=request.POST.get("taken_at"), lat=request.POST.get("lat"), lng=request.POST.get("lng"),
            visit_id=int(visit) if visit.isdigit() else None,
        )
    except photos.PhotoError as e:
        return _fail(str(e))
    return JsonResponse({"ok": True, "video": photos.video_dict(v, request.user)})


@require_POST
def delete_video(request, pk):
    v = get_object_or_404(JobFile.objects.select_related("job", "uploaded_by"), pk=pk, kind=JobFile.Kind.VIDEO)
    if not photos.can_delete(request.user, v):
        return _fail("You can't delete this video.", 403)
    photos.delete_photo(v)
    return JsonResponse({"ok": True})


@require_POST
def update(request, pk):
    p = _photo(pk)
    if not photos.can_edit(request.user, p):
        return _fail("You can't change this photo.", 403)
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        return _fail("Unreadable request.")
    if "tags" in body:
        p.tags = photos.clean_tags(body["tags"])
    if "caption" in body:
        p.caption = str(body["caption"]).strip()[:300]
    p.save()
    return JsonResponse({"ok": True, "photo": photos.photo_dict(p, request.user)})


@require_POST
def annotate(request, pk):
    p = _photo(pk)
    if not photos.can_edit(request.user, p):
        return _fail("You can't change this photo.", 403)
    try:
        if request.POST.get("reset") == "1":
            photos.clear_annotation(p)
        else:
            f = request.FILES.get("image")
            if not f:
                return _fail("No picture came through.")
            photos.save_annotation(p, f)
    except photos.PhotoError as e:
        return _fail(str(e))
    return JsonResponse({"ok": True, "photo": photos.photo_dict(p, request.user)})


@require_POST
def delete(request, pk):
    p = _photo(pk)
    if not photos.can_delete(request.user, p):
        return _fail("You can't delete this photo.", 403)
    photos.delete_photo(p)
    return JsonResponse({"ok": True})


def report(request, pk):
    job = _job(pk)
    if not photos.can_view(request.user, job):
        raise PermissionDenied
    ids = [int(x) for x in request.GET.get("ids", "").split(",") if x.strip().isdigit()][:200]
    qs = photos.job_photos(job)
    chosen = list(qs.filter(pk__in=ids)) if ids else list(qs)
    if not chosen:
        raise Http404
    chosen.sort(key=lambda p: (p.taken_at or p.created_at, p.pk))
    # Pictures taken for a checklist item say which checklist and item they belong to; "cl=0" leaves them out.
    from .models import JobChecklistItem
    from_checklist = {i.photo_id: i for i in JobChecklistItem.objects.filter(checklist__job=job, photo_id__in=[p.pk for p in chosen]).select_related("checklist")}
    show_cl = request.GET.get("cl", "1") == "1"
    if not show_cl:
        chosen = [p for p in chosen if p.pk not in from_checklist]
        if not chosen:
            raise Http404
    rows = [photos.photo_dict(p, request.user) for p in chosen]
    for r in rows:
        r["tag_text"] = ", ".join(photos.TAG_LABELS[t] for t in r["tags"])
        item = from_checklist.get(r["id"])
        if item:
            r["checklist"] = f"{item.checklist.name}: {item.text}"
            if r["caption"] == r["checklist"]:
                r["caption"] = ""                       # the same words are shown as the checklist label
    today = timezone.localdate()
    context = {
        "company": branding.site_title(request), "job": job, "job_label": myday.job_label(job), "address": _address(job),
        "customer": job.primary_contact.name, "rows": rows, "count": len(rows),
        "date_line": f"{today:%B} {today.day}, {today.year}", "tag_labels": photos.TAG_LABELS,
        "show_who": request.GET.get("who", "1") == "1", "show_cl": show_cl, "has_checklist_photos": bool(from_checklist),
        "ids_param": ",".join(str(i) for i in ids),
    }
    return render(request, "core/photo_report.html", context)
