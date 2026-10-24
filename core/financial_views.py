"""Reports > Profit and loss, Balance sheet, Cash flow, Job profit (ledger). Rules in core/financials.py."""
from datetime import date

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from . import financials, posting
from .models import Job

PRESETS = (("this_month", "This month"), ("last_month", "Last month"), ("this_quarter", "This quarter"), ("ytd", "This year to date"), ("last_year", "Last year"), ("all", "Since the ledger began"))


def _need(user):
    if not user.has_perm("core.view_journalentry"):
        raise PermissionDenied


def _range(request, default="ytd"):
    today = timezone.localdate()
    g = request.GET
    try:
        first, last = date.fromisoformat(g.get("from", "")), date.fromisoformat(g.get("to", ""))
        if first > last:
            first, last = last, first
        name = "custom"
    except ValueError:
        name = g.get("preset") if g.get("preset") in dict(PRESETS) else default
        first, last = financials.preset(name, today)
    s = posting.start()
    if name == "all" and s:
        first = s
    return first, last, name


def _csv(rep, name, last):
    resp = HttpResponse(rep, content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{name}-{last:%Y-%m-%d}.csv"'
    return resp


def _page(request, rep, first, last, name, extra=None, as_of_only=False):
    return render(request, "core/financial_report.html", {
        **admin.site.each_context(request), "title": rep["title"], "rep": rep, "first": first, "last": last, "preset": name, "presets": PRESETS, "as_of_only": as_of_only,
        "start": posting.start(), "on": posting.is_on(), "nav": request.resolver_match.url_name, **(extra or {}),
    })


def profit_loss(request):
    _need(request.user)
    first, last, name = _range(request)
    by_month = request.GET.get("view") == "months"
    job = Job.objects.filter(pk=request.GET.get("job") or 0).first()
    rep = financials.profit_and_loss(first, last, by_month, job)
    if request.GET.get("csv"):
        return _csv(financials.as_csv(rep), "profit-and-loss", last)
    return _page(request, rep, first, last, name, {"by_month": by_month, "job": job, "has_view": True})


def balance_sheet(request):
    _need(request.user)
    try:
        as_of = date.fromisoformat(request.GET.get("to", ""))
    except ValueError:
        as_of = timezone.localdate()
    rep = financials.balance_sheet(as_of)
    if request.GET.get("csv"):
        return _csv(financials.as_csv(rep), "balance-sheet", as_of)
    return _page(request, rep, as_of, as_of, "custom", as_of_only=True)


def cash_flow(request):
    _need(request.user)
    first, last, name = _range(request)
    by_month = request.GET.get("view") == "months"
    rep = financials.cash_flow(first, last, by_month)
    if request.GET.get("csv"):
        return _csv(financials.as_csv(rep), "cash-flow", last)
    return _page(request, rep, first, last, name, {"by_month": by_month, "has_view": True})


def job_profit(request):
    _need(request.user)
    first, last, name = _range(request)
    rep = financials.job_profit(first, last)
    if request.GET.get("csv"):
        return _csv(financials.job_csv(rep), "job-profit-ledger", last)
    return render(request, "core/job_profit_ledger.html", {
        **admin.site.each_context(request), "title": "Job profit (ledger)", "rep": rep, "first": first, "last": last, "preset": name, "presets": PRESETS,
        "start": posting.start(), "on": posting.is_on(),
    })
