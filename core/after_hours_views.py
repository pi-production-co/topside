"""Setup > After-hours alerts (rules in core/after_hours.py)."""
from datetime import timedelta

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import after_hours, oncall, sms
from .models import AfterHoursAlert, AfterHoursSettings
from .roles import may_after_hours


def _hour(value, default, low, high):
    try:
        return max(low, min(int(value), high))
    except (TypeError, ValueError):
        return default


@never_cache
def after_hours_page(request):
    if not may_after_hours(request.user):
        raise PermissionDenied
    s = AfterHoursSettings.current()
    if request.method == "POST":
        P = request.POST
        s.enabled = bool(P.get("enabled"))
        for f in ("weekends_count", "on_web", "on_leak", "on_voicemail", "on_text", "by_text", "by_email", "nudge_owner"):
            setattr(s, f, bool(P.get(f)))
        s.day_start_hour = _hour(P.get("day_start_hour"), 7, 0, 23)
        s.day_end_hour = _hour(P.get("day_end_hour"), 18, 1, 24)
        s.nudge_minutes = _hour(P.get("nudge_minutes"), 30, 0, 1440)
        s.save()
        messages.success(request, "Saved.")
        return HttpResponseRedirect(reverse("after_hours"))
    now = timezone.now()
    who, note = after_hours.recipients("web", now)
    techs, _ = after_hours.recipients("leak", now)
    ctx = {**admin.site.each_context(request), "title": "After-hours alerts", "s": s, "who": who, "techs": techs, "note": note,
           "now_after": after_hours.is_after_hours(now, s), "recent": list(AfterHoursAlert.objects.all()[:15]), "text_ready": sms.configured(),
           "on_call_url": reverse("on_call"), "week": oncall.for_date(timezone.localdate())}
    return render(request, "core/after_hours.html", ctx)
