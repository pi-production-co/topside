"""Apply a job kit from the job overview page (r266)."""
from datetime import date

from django.contrib import messages
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse

from . import jobkit
from .models import Job, JobKit


def apply_kit(request, pk):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if not request.user.has_perm("core.change_job"):
        raise Http404
    job = get_object_or_404(Job, pk=pk)
    back = redirect(reverse("job_overview", args=[job.pk]) + "#jo-kits")
    try:
        kit = JobKit.objects.get(pk=int(request.POST.get("kit") or 0), active=True)
    except (ValueError, JobKit.DoesNotExist):
        messages.error(request, "Pick a kit first.")
        return back
    try:
        start = date.fromisoformat(request.POST["start_on"]) if request.POST.get("start_on") else None
    except ValueError:
        messages.error(request, "That start date is not a date.")
        return back
    parts = request.POST.getlist("parts") or None
    try:
        res = jobkit.apply(job, kit, user=request.user, start_on=start, parts=parts)
    except jobkit.KitError as e:
        messages.error(request, str(e))
        return back
    messages.success(request, f"{kit.name} added: " + "; ".join(res["added"]) + ".")
    if res["skipped"]:
        messages.warning(request, "Left out: " + "; ".join(res["skipped"]) + ".")
    return back
