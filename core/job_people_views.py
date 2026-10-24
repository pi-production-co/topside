"""The "Jobs missing people" page (rules in core/job_people.py)."""
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.shortcuts import render

from . import job_people


def may_view(user):
    return user.has_perm("core.view_job") or user.has_perm("core.change_job")


def people_page(request):
    if not may_view(request.user):
        raise PermissionDenied
    rows = job_people.gaps()
    return render(request, "core/job_people.html", {
        **admin.site.each_context(request), "title": "Jobs missing people", "rows": rows, "total": len(rows),
        "can_change": request.user.has_perm("core.change_job"),
    })
