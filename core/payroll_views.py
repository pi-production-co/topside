"""Time & payroll > Payroll hours: the weekly hours report for whoever runs payroll (rules in core/payroll_hours.py)."""
from datetime import timedelta

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import payroll_hours


def _report(request):
    u = request.user
    if not (u.has_perm("core.view_timeentry") or u.has_perm("core.change_timeentry")):
        raise PermissionDenied
    return payroll_hours.build(payroll_hours.week_start(text=request.GET.get("week")))


@never_cache
def payroll_page(request):
    rep = _report(request)
    entries = reverse("admin:core_timeentry_changelist")
    ctx = {**admin.site.each_context(request), "title": "Payroll hours", "rep": rep, "week_value": rep["monday"].isoformat(),
           "csv_url": reverse("payroll_hours_csv") + f"?week={rep['monday'].isoformat()}",
           "unapproved_url": entries + "?approved_at__isempty=1", "open_url": entries + "?clock_out__isempty=1",
           "days": [rep["monday"] + timedelta(days=i) for i in range(7)]}
    return render(request, "core/payroll_hours.html", ctx)


@never_cache
def payroll_csv(request):
    rep = _report(request)
    resp = HttpResponse(payroll_hours.to_csv(rep), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="payroll-hours-{rep["monday"].isoformat()}.csv"'
    return resp
