"""Reports > Money summary (core/lite_books.py). No ledger needed."""
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from . import lite_books
from .roles import may_profit


def money_summary(request):
    if not may_profit(request.user):
        raise PermissionDenied
    rep = lite_books.build(request.GET.get("period", "ytd"))
    if request.GET.get("format") == "csv":
        resp = HttpResponse(lite_books.as_csv(rep), content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="money-summary-{timezone.localdate():%Y%m%d}.csv"'
        return resp
    return render(request, "core/money_summary.html", {**admin.site.each_context(request), "title": "Money summary", "r": rep, "periods": lite_books.PERIODS})
