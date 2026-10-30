"""Schedule > On call: see the next weeks, change one, or fill many in turn (rules in core/oncall.py)."""
from datetime import date, timedelta

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import oncall
from .models import Employee

SHOW_WEEKS = 12


def can_see(user):
    return user.is_authenticated and (user.has_perm("core.view_scheduleentry") or user.has_perm("core.change_scheduleentry"))


def can_edit(user):
    return user.is_authenticated and user.has_perm("core.change_scheduleentry")


def _emp(pk):
    return Employee.objects.filter(pk=pk or 0, active=True).first()


def _date(raw, default):
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return default


@never_cache
def on_call(request):
    if not can_see(request.user):
        raise PermissionDenied
    this = oncall.monday(timezone.localdate())
    if request.method == "POST":
        if not can_edit(request.user):
            raise PermissionDenied
        P = request.POST
        if P.get("do") == "fill":
            try:
                n = oncall.fill_in_turn(_date(P.get("start"), this), int(P.get("weeks") or 0), [_emp(x) for x in P.getlist("est")], [_emp(x) for x in P.getlist("tech")], replace=P.get("replace") == "1")
                messages.success(request, f"Filled {n} week{'s' if n != 1 else ''}." if n else "Nothing to fill: those weeks are already set.")
            except ValueError as exc:
                messages.error(request, str(exc))
        else:
            week = _date(P.get("week"), None)
            if week:
                oncall.save_week(week, _emp(P.get("estimator")), [_emp(P.get("tech1")), _emp(P.get("tech2"))], (P.get("note") or "").strip())
                messages.success(request, f"Saved the week of {week:%b} {week.day}.")
        return HttpResponseRedirect(reverse("on_call"))
    context = {
        **admin.site.each_context(request), "title": "On call", "rows": oncall.rows(this, SHOW_WEEKS), "people": oncall.people(),
        "can_edit": can_edit(request.user), "start": this, "schedule_url": reverse("schedule_board"),
    }
    return render(request, "core/on_call.html", context)
