"""Setup > Job numbers: switch imported jobs from Topside's J00123 to their Housecall Pro number (see core/job_numbers.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from . import job_numbers
from .roles import may_hcp_import

SAMPLE = 12


def job_numbers_page(request):
    if not may_hcp_import(request.user):
        raise PermissionDenied
    if request.method == "POST":
        n = job_numbers.apply()
        messages.success(request, f"Done: {n:,} job{'s' if n != 1 else ''} now show the Housecall Pro number." if n else "Nothing to change.")
        return HttpResponseRedirect(reverse("job_numbers"))
    changes = job_numbers.plan()
    context = {**admin.site.each_context(request), "title": "Job numbers", "count": len(changes),
               "sample": [(j.job_number, number, j.primary_contact.name) for j, number in changes[:SAMPLE]]}
    return render(request, "core/job_numbers.html", context)
