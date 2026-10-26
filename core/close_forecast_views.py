"""Predicted vs actual: the report page, and the small control estimators use to say how likely a job is to sell (rules in core/close_forecast.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import close_forecast as cf, leads
from .models import Job
from .roles import sees_sales_report


def forecast_page(request):
    if not sees_sales_report(request):
        raise PermissionDenied
    today = timezone.localdate()
    options = leads.periods(today)
    key = request.GET.get("period") if request.GET.get("period") in {o[0] for o in options} else "90"
    _k, label, start, end = next(o for o in options if o[0] == key)
    data = cf.report(start, end)
    ctx = {**admin.site.each_context(request), "title": "Predicted vs actual", "periods": [(o[0], o[1]) for o in options], "period": key, "label": label, "start": start, "end": end,
           "levels": cf.LEVELS, **data}
    return render(request, "core/close_forecast.html", ctx)


@require_POST
def set_guess(request, pk):
    if not request.user.has_perm("core.change_job"):
        raise PermissionDenied
    job = Job.objects.select_related("stage", "sales_rep").filter(pk=pk).first()
    if job is None:
        raise Http404
    try:
        p = cf.set_guess(job, request.POST.get("percent"), request.user)
        messages.success(request, f"Saved: {p}% chance this sells." if p else "Cleared your guess on this job.")
    except cf.GuessError as exc:
        messages.error(request, str(exc))
    back = request.POST.get("next") or request.META.get("HTTP_REFERER") or ""
    if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}):
        back = reverse("job_overview", args=[pk])
    return HttpResponseRedirect(back)
