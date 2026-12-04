"""The Getting started page and the three small addresses behind the welcome tour (rules in core/onboarding.py). Signed-in staff only; each person sees and changes only their own progress."""
import json

from django.contrib import admin
from django.http import HttpResponseRedirect, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import assistant, onboarding


def _staff(request):
    u = request.user
    return u.is_authenticated and u.is_staff and u.is_active


@never_cache
def page(request):
    steps = onboarding.checklist(request)
    done = sum(1 for s in steps if s["done"])
    return render(request, "core/getting_started.html", {
        **admin.site.each_context(request), "title": "Getting started", "steps": steps, "done": done, "total": len(steps), "pct": round(100 * done / len(steps)) if steps else 0,
        "role": onboarding.role_label(request.user), "help_on": assistant.enabled(), "groups": onboarding.menu_summary(request), "tour_seen": onboarding.tour_seen(request.user),
        **_schedule_choice(request.user)})


def _schedule_choice(user):
    """r399: the How Schedule opens card, for people who can open the schedule."""
    from . import schedule_pref
    if not (user.has_perm("core.view_scheduleentry") or user.has_perm("core.change_scheduleentry")):
        return {}
    return {"sched_views": schedule_pref.choices(), "sched_view": schedule_pref.get(user)}


@never_cache
def tour(request):
    """Whether to show the welcome tour (a login that has not seen it, or any login asking to replay it), the steps, and the token the page needs to say it is finished."""
    if not _staff(request):
        return JsonResponse({"show": False}, status=403)
    replay = request.GET.get("replay") == "1"
    show = replay or not onboarding.tour_seen(request.user)
    out = {"show": show, "csrf": get_token(request)}
    if show:
        out["steps"] = onboarding.tour_steps(request)
    return JsonResponse(out)


@require_POST
def tour_done(request):
    if not _staff(request):
        return JsonResponse({"ok": False}, status=403)
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        data = {}
    onboarding.finish_tour(request.user, skipped=bool(isinstance(data, dict) and data.get("skipped")))
    return JsonResponse({"ok": True})


@require_POST
def toggle(request):
    """Tick or untick one checklist step, for this login only. A step this person cannot have is ignored."""
    if not _staff(request):
        return JsonResponse({"ok": False}, status=403)
    key = (request.POST.get("key") or "").strip()
    if key in {s["key"] for s in onboarding.steps_for(request)}:
        onboarding.set_done(request.user, key, request.POST.get("done") == "1")
    if request.headers.get("x-requested-with") == "fetch" or "application/json" in request.headers.get("accept", ""):
        return JsonResponse({"ok": True})
    return HttpResponseRedirect(reverse("getting_started"))
