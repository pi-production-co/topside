"""Roof pins: the page and the small endpoints it calls (rules in core/roof_pins.py)."""
from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import myday, photos, roof_pins as rp
from .models import Building, Job, RoofPin, RoofPlan


def _fail(msg, status=400):
    return JsonResponse({"ok": False, "error": msg}, status=status)


def _address(job):
    s = job.site
    return ", ".join(x for x in [s.address, s.city, s.state, s.zip_code] if x)


@never_cache
def roof_page(request, pk):
    job = get_object_or_404(Job.objects.select_related("site", "primary_contact"), pk=pk)
    if not rp.can_view(request.user, job):
        raise PermissionDenied
    if request.method == "GET" and not RoofPlan.objects.filter(job=job).exists() and rp.ensure_first_view(job, request.user):
        messages.info(request, "Here is the satellite view of this address. If the roof isn't in the middle, tap Adjust the view before you add pins.")
    plans = [rp.plan_dict(p, request.user) for p in RoofPlan.objects.filter(job=job).select_related("building")]
    want = request.GET.get("plan", "")
    current = next((p["id"] for p in plans if str(p["id"]) == want), plans[0]["id"] if plans else None)
    can_add = rp.can_add(request.user, job)
    sat_ready = rp.satellite_ready()
    center = rp.job_center(job) if can_add and sat_ready else None
    job_photos = [{"id": f.pk, "label": f.caption or f"Photo {f.pk}", "thumb": f.thumb.url if f.thumb else f.file.url} for f in photos.job_photos(job)[:60]] if can_add else []
    ctx = {
        **admin.site.each_context(request), "title": "Roof pins", "job": job, "job_label": myday.job_label(job), "address": _address(job), "can_add": can_add,
        "buildings": Building.objects.filter(property=job.site) if can_add else [], "job_photos": job_photos, "has_plans": bool(plans),
        "sat_ready": sat_ready, "center": center,
        "job_url": reverse("job_overview", args=[job.pk]) if request.user.has_perm("core.view_job") else "",
        "photos_url": reverse("job_photos", args=[job.pk]),
        "config": {"plans": plans, "current": current, "canAdd": can_add, "kinds": rp.KINDS, "job": job.pk, "address": _address(job), "size": rp.SAT_SIZE,
                   "sat": {"ready": sat_ready, "center": center, "zoom": rp.SAT_DEFAULT_ZOOM, "min": rp.SAT_MIN_ZOOM, "max": rp.SAT_MAX_ZOOM, "url": rp.STATIC_URL,
                           "key": getattr(settings, "GOOGLE_MAPS_API_KEY", "") if sat_ready and can_add else ""},
                   "urls": {"reframe": reverse("roof_plan_reframe", args=[0]), "add": reverse("roof_pin_add"), "update": reverse("roof_pin_update", args=[0]), "remove": reverse("roof_pin_remove", args=[0])}},
    }
    return render(request, "core/roof_pins.html", ctx)


@require_POST
def plan_add(request, pk):
    job = get_object_or_404(Job, pk=pk)
    if not rp.can_add(request.user, job):
        raise PermissionDenied
    photo = request.POST.get("photo", "")
    building = Building.objects.filter(pk=request.POST["building"]).first() if request.POST.get("building", "").isdigit() else None
    if request.POST.get("source") == "satellite":
        try:
            plan = rp.create_satellite_plan(job, request.user, request.POST.get("lat"), request.POST.get("lng"), request.POST.get("zoom"), request.POST.get("name", ""), building)
        except rp.PinError as exc:
            messages.error(request, str(exc))
            return HttpResponseRedirect(reverse("roof_pins", args=[job.pk]))
        messages.success(request, f"Added \"{plan.name}\". Tap Add a pin, then tap the roof where it is.")
        return HttpResponseRedirect(reverse("roof_pins", args=[job.pk]) + f"?plan={plan.pk}")
    try:
        plan = rp.create_plan(job, request.user, request.POST.get("name", ""), upload=request.FILES.get("image"),
                              photo_id=int(photo) if photo.isdigit() else None, building=building)
    except rp.PinError as exc:
        messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("roof_pins", args=[job.pk]))
    messages.success(request, f"Added \"{plan.name}\". Tap Add a pin, then tap the roof where it is.")
    return HttpResponseRedirect(reverse("roof_pins", args=[job.pk]) + f"?plan={plan.pk}")


@require_POST
def plan_reframe(request, pk):
    plan = get_object_or_404(RoofPlan.objects.select_related("job"), pk=pk)
    if not rp.can_add(request.user, plan.job):
        return _fail("You can't change this job's pictures.", 403)
    try:
        rp.reframe(plan, request.POST.get("lat"), request.POST.get("lng"), request.POST.get("zoom"))
    except rp.PinError as exc:
        return _fail(str(exc))
    return JsonResponse({"ok": True, "plan": rp.plan_dict(plan, request.user)})


@require_POST
def plan_delete(request, pk):
    plan = get_object_or_404(RoofPlan.objects.select_related("job"), pk=pk)
    if not request.user.has_perm("core.delete_jobfile"):
        raise PermissionDenied
    job_pk = plan.job_id
    rp.delete_plan(plan)
    messages.success(request, "Roof picture and its pins removed.")
    return HttpResponseRedirect(reverse("roof_pins", args=[job_pk]))


@require_POST
def pin_add(request):
    plan = RoofPlan.objects.select_related("job").filter(pk=request.POST.get("plan") if request.POST.get("plan", "").isdigit() else 0).first()
    if not plan:
        return _fail("That roof picture no longer exists. Refresh the page.", 404)
    if not rp.can_add(request.user, plan.job):
        return _fail("You can't add pins to this job.", 403)
    try:
        pin = rp.add_pin(plan, request.user, request.POST.get("x"), request.POST.get("y"), request.POST.get("kind"), request.POST.get("note"),
                         request.POST.get("lat"), request.POST.get("lng"), request.POST.get("accuracy"), upload=request.FILES.get("photo"))
    except rp.PinError as exc:
        return _fail(str(exc))
    return JsonResponse({"ok": True, "pin": rp.pin_dict(pin, request.user)})


def _pin(pk):
    return get_object_or_404(RoofPin.objects.select_related("plan__job", "created_by", "fixed_by", "photo"), pk=pk)


@require_POST
def pin_update(request, pk):
    pin = _pin(pk)
    if not rp.can_add(request.user, pin.plan.job):
        return _fail("You can't change pins on this job.", 403)
    post = request.POST
    try:
        if "fixed" in post:
            rp.set_fixed(pin, request.user, post.get("fixed") == "1")
        if any(k in post for k in ("kind", "note", "x", "y")):
            moved = "x" in post and "y" in post
            rp.update_pin(pin, kind=post.get("kind"), note=post.get("note"), x=post.get("x") if moved else None, y=post.get("y") if moved else None)
    except rp.PinError as exc:
        return _fail(str(exc))
    pin.refresh_from_db()
    return JsonResponse({"ok": True, "pin": rp.pin_dict(_pin(pin.pk), request.user)})


@require_POST
def pin_remove(request, pk):
    pin = _pin(pk)
    if not rp.can_remove(request.user, pin):
        return _fail("Only the person who dropped this pin (within a day) or the office can remove it. Mark it fixed instead.", 403)
    pin.delete()
    return JsonResponse({"ok": True})
