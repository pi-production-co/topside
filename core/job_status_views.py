"""Waiting-on status and the "Stuck and waiting" page (see core/job_status.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import job_status
from .models import Job


def _back(request, job):
    nxt = request.POST.get("next", "")
    if nxt.startswith("/") and not nxt.startswith("//"):
        return HttpResponseRedirect(nxt)
    return HttpResponseRedirect(reverse("job_overview", args=[job.pk]) + "#jo-status")


@require_POST
def hold_set(request, pk):
    if not job_status.may_change(request.user):
        raise PermissionDenied
    job = get_object_or_404(Job, pk=pk)
    owner_id = (request.POST.get("follow_up_owner") or "").strip()
    # Re-check against the same list the form offers: a posted id outside it (hand-edited, stale page) is dropped rather than trusted.
    owner = next((e for e in job_status.followup_owner_choices() if str(e.pk) == owner_id), None) if owner_id.isdigit() else None
    try:
        job_status.place_hold(job, request.POST.get("reason", ""), request.POST.get("note", ""), job_status.parse_date(request.POST.get("expected_on")), request.user,
                               follow_up_owner=owner, follow_up_on=job_status.parse_date(request.POST.get("follow_up_on")))
        messages.success(request, "Marked as waiting.")
    except job_status.HoldError as exc:
        messages.error(request, str(exc))
    return _back(request, job)


@require_POST
def hold_clear(request, pk):
    if not job_status.may_change(request.user):
        raise PermissionDenied
    job = get_object_or_404(Job, pk=pk)
    try:
        job_status.clear_hold(job, request.user)
        messages.success(request, "No longer waiting. It is back in motion.")
    except job_status.HoldError as exc:
        messages.error(request, str(exc))
    return _back(request, job)


def stuck_page(request):
    u = request.user
    if not (u.has_perm("core.view_job") or u.has_perm("core.change_job")):
        raise PermissionDenied
    rep = job_status.stuck_report()
    deposits = job_status.deposit_report()
    return render(request, "core/stuck_jobs.html", {
        **admin.site.each_context(request), "title": "Stuck and waiting", "rep": rep, "sections": [("waiting", "Waiting on something", rep["waiting"]), ("late", "Behind schedule", rep["late"]), ("stalled", "Stuck in a stage", rep["stalled"])], "stale_days": job_status.STALE_DAYS, "deposits": deposits,
        "total": len(rep["waiting"]) + len(rep["late"]) + len(rep["stalled"]) + len(deposits),
    })
