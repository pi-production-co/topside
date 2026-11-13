"""Setup > Page usage: which pages the team opens, and which nobody does (core/usage.py). Owners and admins only."""
import csv

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache

from . import usage

PERIODS = ((30, "Last 30 days"), (90, "Last 90 days"), (365, "Last year"))


def can_see(user):
    return user.is_superuser or user.has_perm("auth.add_user")


@never_cache
def usage_page(request):
    if not can_see(request.user):
        raise PermissionDenied
    try:
        days = int(request.GET.get("days", 30))
    except ValueError:
        days = 30
    days = days if days in dict(PERIODS) else 30
    usage.prune()
    data = usage.report(days)
    if request.GET.get("format") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="page-usage-{days}-days.csv"'
        w = csv.writer(resp)
        w.writerow(["Page", "Area", "Views", "People", "Last opened", "Used by"])
        for r in data["rows"]:
            w.writerow([r["title"], r["area"], r["views"], r["people"], r["last"], r["used_by"]])
        for r in data["never"]:
            w.writerow([r["title"], r["area"], 0, 0, "", "not opened"])
        return resp
    ctx = {**admin.site.each_context(request), "title": "Page usage", "periods": PERIODS, **data, "tracking": usage.enabled()}
    return render(request, "core/usage.html", ctx)
