"""The Rep activity report (rules in core/rep_activity.py)."""
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.utils import timezone

from . import leads, rep_activity
from .roles import sees_sales_report


def rep_activity_page(request):
    if not sees_sales_report(request):
        raise PermissionDenied
    today = timezone.localdate()
    options = leads.periods(today)
    key = request.GET.get("period") if request.GET.get("period") in {o[0] for o in options} else "30"
    _k, label, start, end = next(o for o in options if o[0] == key)
    sort = request.GET.get("sort") if request.GET.get("sort") in rep_activity.KEYS else "revenue"
    data = rep_activity.build(start, end, sort)
    ctx = {**admin.site.each_context(request), "title": "Rep activity", "periods": [(o[0], o[1]) for o in options], "period": key, "label": label, "start": start, "end": end,
           "data": data, "metrics": rep_activity.METRICS, "sort": sort}
    return render(request, "core/rep_activity.html", ctx)
