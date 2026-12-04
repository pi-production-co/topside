"""r399: the Schedule menu opens each person's chosen view; the first time, it asks (rules in core/schedule_pref.py)."""
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.http import require_POST

from . import schedule_pref


def _may(user):
    return user.has_perm("core.view_scheduleentry") or user.has_perm("core.change_scheduleentry")


def home(request):
    """Where the Schedule menu goes: the person's view, or the one-time question."""
    if not _may(request.user):
        raise PermissionDenied
    key = schedule_pref.get(request.user)
    if key:
        return HttpResponseRedirect(schedule_pref.url_for(key))
    return render(request, "core/schedule_choose.html", {**admin.site.each_context(request), "title": "How should Schedule open?",
                                                          "views": schedule_pref.choices()})


@require_POST
def choose(request):
    if not _may(request.user):
        raise PermissionDenied
    key = request.POST.get("view", "")
    schedule_pref.put(request.user, key)
    return HttpResponseRedirect(schedule_pref.safe_next(request, schedule_pref.url_for(key)))
