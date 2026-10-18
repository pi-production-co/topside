"""Sales & money > Quoted vs actual margin (rules in core/margin_report.py)."""
from urllib.parse import urlencode

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import margin_report, profit
from .models import Job
from .roles import may_profit


@never_cache
def margin_page(request):
    if not may_profit(request.user):
        raise PermissionDenied
    rep = margin_report.build(request.GET)
    f = rep["filters"]
    query = urlencode({k: v for k, v in {"period": f["period"], "scope": f["scope"], "sort": f["sort"], "type": f["type"], "rep": f["rep"] or "", "q": f["q"]}.items() if v})
    if request.GET.get("format") == "csv":
        resp = HttpResponse(margin_report.as_csv(rep), content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="quoted-vs-actual-margin-{timezone.localdate():%Y%m%d}.csv"'
        return resp
    lo, hi = rep["range"]
    label = dict(profit.PERIODS)[f["period"]] + (f" ({lo:%b} {lo.day}, {lo.year} to {hi:%b} {hi.day}, {hi.year})" if lo else "")
    ctx = {**admin.site.each_context(request), "title": "Quoted vs actual margin", "r": rep, "f": f, "label": label,
           "periods": profit.PERIODS, "scopes": margin_report.SCOPES, "sorts": margin_report.SORTS, "types": Job.JobType.choices,
           "reps": profit.reps(), "csv_url": f"{reverse('margin_report')}?{query}&format=csv"}
    return render(request, "core/margin.html", ctx)
