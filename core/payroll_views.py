"""Time & payroll > Payroll hours: the weekly hours report for whoever runs payroll (rules in core/payroll_hours.py)."""
from datetime import timedelta

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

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
           "days": [rep["monday"] + timedelta(days=i) for i in range(7)],
           "can_change": request.user.has_perm("core.change_timeentry"), "open_all": request.GET.get("open") == "all",
           "opened": request.GET.get("person", "")}
    return render(request, "core/payroll_hours.html", ctx)


@require_POST
def payroll_approve(request):
    """r402: approve time entries right from Payroll hours (one entry, or everything for one person that week)."""
    if not request.user.has_perm("core.change_timeentry"):
        raise PermissionDenied
    ids = [int(x) for x in request.POST.get("ids", "").split(",") if x.strip().isdigit()]
    n = payroll_hours.approve(ids, by=getattr(request.user, "employee", None))
    messages.success(request, f"Approved {n} time entr{'y' if n == 1 else 'ies'}.")
    week = payroll_hours.week_start(text=request.POST.get("week"))
    person = request.POST.get("person", "")
    return redirect(reverse("payroll_hours") + f"?week={week.isoformat()}" + (f"&person={person}" if person.isdigit() else "") + (f"#p{person}" if person.isdigit() else ""))


@never_cache
def payroll_csv(request):
    rep = _report(request)
    resp = HttpResponse(payroll_hours.to_csv(rep), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="payroll-hours-{rep["monday"].isoformat()}.csv"'
    return resp
