"""Reports > Sales report (rules and definitions in core/sales_report.py)."""
from datetime import timedelta

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import sales_report
from .models import Job


def may_view(user):
    can = lambda m: user.has_perm(f"core.view_{m}") or user.has_perm(f"core.change_{m}")
    return can("job") and can("estimate")


def _report(request):
    if not may_view(request.user):
        raise PermissionDenied
    q = request.GET
    today = timezone.localdate()
    try:
        end_year = int(q.get("year") or today.year)
    except ValueError:
        end_year = today.year
    end_year = min(max(end_year, 2000), today.year + 1)
    years = [end_year - i for i in range(sales_report.YEARS)]
    jtype = q.get("type") if q.get("type") in dict(Job.JobType.choices) else ""
    work = q.get("work") if q.get("work") in dict(Job.WorkType.choices) else ""
    cust = q.get("customer") if q.get("customer") in dict(Job.CustomerType.choices) else ""
    try:
        rep_id = int(q.get("rep")) if q.get("rep") else None
    except ValueError:
        rep_id = None
    try:
        pm_id = int(q.get("pm")) if q.get("pm") else None
    except ValueError:
        pm_id = None
    rep = sales_report.build(group=q.get("group", "rep"), years=years, ytd=q.get("ytd") == "1", today=today, job_type=jtype, rep_id=rep_id, pm_id=pm_id, work_type=work, customer_type=cust)
    return rep, {"year": end_year, "type": jtype, "work": work, "customer": cust, "rep": rep_id, "pm": pm_id}


@never_cache
def sales_report_page(request):
    rep, sel = _report(request)
    metric = request.GET.get("metric") if request.GET.get("metric") in sales_report.METRICS else "revenue"
    years = rep["years"]
    cur, prev = years[0], years[1]
    cards = []
    for m in ("leads", "est_sent", "sold", "revenue", "lead_rate", "est_rate"):
        t = rep["totals"]
        cards.append({"label": sales_report.METRICS[m][0], "value": sales_report.fmt(m, t[cur][m]), "prev": sales_report.fmt(m, t[prev][m]),
                      "change": sales_report.change(m, t[cur][m], t[prev][m])})
    full = [{"label": r["label"], "cells": [{k: sales_report.fmt(k, r["by_year"][cur][k]) for k in sales_report.METRICS}]} for r in rep["rows"]]
    for row, r in zip(full, rep["rows"]):
        row["cells"] = {k: sales_report.fmt(k, r["by_year"][cur][k]) for k in sales_report.METRICS}
        row["sold_vs"] = sales_report.change("revenue", r["by_year"][cur]["revenue"], r["by_year"][prev]["revenue"])
    compare = []
    for r in rep["rows"]:
        vals = [r["by_year"][y][metric] for y in years]
        compare.append({"label": r["label"], "vals": [sales_report.fmt(metric, v) for v in vals], "vs": sales_report.change(metric, vals[0], vals[1])})
    tot_vals = [rep["totals"][y][metric] for y in years]
    keep = {k: v for k, v in request.GET.items() if v}
    csv_q = "&".join(f"{k}={v}" for k, v in keep.items() if k != "metric")
    ctx = {**admin.site.each_context(request), "title": "Sales report", "rep": rep, "sel": sel, "cards": cards, "metric": metric,
           "metrics": [(k, v[0]) for k, v in sales_report.METRICS.items()], "groups": list(sales_report.GROUPS.items()),
           "years": years, "cur": cur, "prev": prev, "full": full, "compare": compare,
           "total_cells": {k: sales_report.fmt(k, rep["totals"][cur][k]) for k in sales_report.METRICS},
           "total_compare": [sales_report.fmt(metric, v) for v in tot_vals], "total_vs": sales_report.change(metric, tot_vals[0], tot_vals[1]),
           "job_types": list(Job.JobType.choices), "works": list(Job.WorkType.choices), "customers": list(Job.CustomerType.choices), "reps": sales_report.rep_choices(), "pms": sales_report.pm_choices(), "csv_url": reverse("sales_report_csv") + (f"?{csv_q}" if csv_q else ""),
           "metric_label": sales_report.METRICS[metric][0], "ytd": rep["ytd"],
           "ytd_note": f"through {rep['today']:%B} {rep['today'].day}" if rep["ytd"] else "",
           "year_options": [timezone.localdate().year - i for i in range(7)]}
    return render(request, "core/sales_report.html", ctx)


@never_cache
def sales_report_csv(request):
    rep, _ = _report(request)
    resp = HttpResponse(sales_report.to_csv(rep), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="sales-report-by-{rep["group"]}-{rep["years"][0]}.csv"'
    return resp
