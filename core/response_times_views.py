"""The Response times report (rules in core/response_times.py)."""
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.utils import timezone

from . import leads, response_times as rt
from .roles import sees_sales_report


def response_times_page(request):
    if not sees_sales_report(request):
        raise PermissionDenied
    today = timezone.localdate()
    options = leads.periods(today)
    key = request.GET.get("period") if request.GET.get("period") in {o[0] for o in options} else "90"
    _k, label, start, end = next(o for o in options if o[0] == key)
    ctx = {**admin.site.each_context(request), "title": "Response times", "periods": [(o[0], o[1]) for o in options], "period": key, "label": label, "start": start, "end": end,
           "lead": rt.leads(start, end), "est": rt.estimates(start, end)}
    return render(request, "core/response_times.html", ctx)
