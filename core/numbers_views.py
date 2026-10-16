"""Setup > Job numbers: switch imported jobs from Topside's J00123 to their Housecall Pro number (see core/job_numbers.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from . import branding, job_numbers, po_numbers
from .roles import may_hcp_import

SAMPLE = 12


def job_numbers_page(request):
    if not may_hcp_import(request.user):
        raise PermissionDenied
    if request.method == "POST" and "next_po" in request.POST:
        raw = request.POST["next_po"].strip().replace(",", "")
        if raw and not (raw.isdigit() and 0 < int(raw) < 10 ** 15):
            messages.error(request, "Type the next PO number as digits only, for example 13670. Leave it empty to carry on from the highest number in use.")
        else:
            value = po_numbers.set_next(raw)
            messages.success(request, f"New purchase orders will be numbered from {value}." if value else "New purchase orders will carry on from the highest number in use.")
        return HttpResponseRedirect(reverse("job_numbers"))
    if request.method == "POST" and "next_number" in request.POST:
        raw = request.POST["next_number"].strip().replace(",", "")
        if raw and not (raw.isdigit() and 0 < int(raw) < 10 ** 15):
            messages.error(request, "Type the next job number as digits only, for example 29000123. Leave it empty to go back to J numbers.")
        else:
            value = job_numbers.set_next(raw)
            messages.success(request, f"New jobs will be numbered from {value}." if value else "New jobs will get J numbers again.")
        return HttpResponseRedirect(reverse("job_numbers"))
    if request.method == "POST":
        n = job_numbers.apply()
        messages.success(request, f"Done: {n:,} job{'s' if n != 1 else ''} now show the Housecall Pro number." if n else "Nothing to change.")
        return HttpResponseRedirect(reverse("job_numbers"))
    changes = job_numbers.plan()
    top = job_numbers.highest()
    context = {**admin.site.each_context(request), "title": "Job numbers", "count": len(changes), "top": top, "suggest": top + 1 if top else "",
               "next_number": branding.current().next_job_number or "",
               "next_po": branding.current().next_po_number or "", "po_top": po_numbers.highest(),
               "sample": [(j.job_number, number, j.primary_contact.name) for j, number in changes[:SAMPLE]]}
    return render(request, "core/job_numbers.html", context)


def split_day(request, pk):
    """POST from a day on the job page: split that day out into its own job (owner and admin logins only)."""
    from django.http import Http404
    from django.shortcuts import get_object_or_404

    from . import job_split
    from .models import Job, ScheduleEntry
    if not may_hcp_import(request.user):
        raise PermissionDenied
    if request.method != "POST":
        raise Http404
    job = get_object_or_404(Job, pk=pk)
    visit = get_object_or_404(ScheduleEntry, pk=request.POST.get("visit") or 0, job=job)
    raw = (request.POST.get("price") or "0").strip().replace("$", "").replace(",", "")
    try:
        cents = int(round(float(raw or 0) * 100))
        if cents < 0:
            raise ValueError
    except ValueError:
        messages.error(request, "Type the new job's price as a dollar amount, for example 179 (or leave it empty for $0).")
        return HttpResponseRedirect(reverse("admin:core_job_change", args=[job.pk]))
    try:
        new = job_split.split(job.pk, visit.pk, cents, request.user)
    except job_split.CannotSplit as exc:
        messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("admin:core_job_change", args=[job.pk]))
    messages.success(request, f"Day split out as job {new.job_number}. Check the price on both jobs.")
    return HttpResponseRedirect(reverse("admin:core_job_change", args=[new.pk]))
