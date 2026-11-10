"""Setup > Name jobs that have none: jobs with a blank name get "Re-roof 2026.10.02" style names (rules in core/job_names.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from . import job_names
from .models import Job
from .roles import may_hcp_import

SHOW = 40


def name_blank_jobs(request):
    if not (may_hcp_import(request.user) and request.user.has_perm("core.change_job")):       # a bulk change to jobs: owner only
        raise PermissionDenied
    if request.method == "POST":
        admin_ = admin.site._registry[Job]
        log = lambda job, text: admin_.log_change(request, job, text)
        if request.POST.get("action") == "relabel":
            n = job_names.relabel(log=log)
            messages.success(request, f"Renamed {n} job{'s' if n != 1 else ''}.") if n else messages.info(request, "No job names say Commercial or Residential.")
        else:
            n = job_names.fill_blank(log=log)
            messages.success(request, f"Named {n} job{'s' if n != 1 else ''}.") if n else messages.info(request, "Every job already has a name.")
        return HttpResponseRedirect(reverse("name_blank_jobs"))
    rows = job_names.plan()
    context = {**admin.site.each_context(request), "title": "Name jobs that have none", "total": len(rows), "rows": rows[:SHOW]}
    wrong = job_names.plan_relabel()
    context.update({"wrong_total": len(wrong), "wrong_rows": wrong[:SHOW]})
    return render(request, "core/name_blank_jobs.html", context)
