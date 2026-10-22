"""Two housekeeping pages for people who came over from Housecall Pro: sort employees from subcontractors, and find insurance jobs."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from . import insurance_scan, people_sort, pmp_scan
from .roles import may_insurance_scan, may_people_sort, may_pmp_scan


def people_sort_page(request):
    if not may_people_sort(request.user):
        raise PermissionDenied
    if request.method == "POST":
        choices = []
        for key, value in request.POST.items():
            if key.startswith("kind_") and value == "sub" and key[5:].isdigit():
                emp_id = int(key[5:])
                choices.append((emp_id, request.POST.get(f"company_{emp_id}", "")))
        if not choices:
            messages.info(request, "Nobody was marked as a subcontractor, so nothing changed.")
        else:
            r = people_sort.convert(choices)
            messages.success(request, f"Done: {r['converted']} moved to Subcontractors ({r['new']} new, {r['merged']} joined an existing one), "
                                      f"{r['visits']} visit{'s' if r['visits'] != 1 else ''} reassigned." + (f" {r['skipped']} skipped." if r["skipped"] else ""))
        return HttpResponseRedirect(reverse("people_sort"))
    context = {**admin.site.each_context(request), "title": "Sort employees and subs", "people": people_sort.people(),
               "subs": list(people_sort.Subcontractor.objects.filter(active=True).order_by("company").values_list("company", flat=True))}
    return render(request, "core/people_sort.html", context)


def insurance_scan_page(request):
    if not may_insurance_scan(request.user):
        raise PermissionDenied
    if request.method == "POST":
        choices = []
        for key in request.POST.getlist("job"):
            if key.isdigit():
                choices.append((int(key), request.POST.get(f"carrier_{key}", "")))
        if not choices:
            messages.info(request, "No jobs were ticked, so nothing changed.")
        else:
            r = insurance_scan.apply(choices)
            messages.success(request, f"Done: {r['made']} job{'s' if r['made'] != 1 else ''} marked as insurance and added to the claim tracker."
                                      + (f" {r['skipped']} skipped (already handled)." if r["skipped"] else ""))
        return HttpResponseRedirect(reverse("insurance_scan"))
    found = insurance_scan.find()
    context = {**admin.site.each_context(request), "title": "Find insurance jobs", "f": found, "claims_url": reverse("claims_tracker")}
    return render(request, "core/insurance_scan.html", context)


def pmp_scan_page(request):
    if not may_pmp_scan(request.user):
        raise PermissionDenied
    if request.method == "POST":
        ids = [int(k) for k in request.POST.getlist("job") if k.isdigit()]
        if not ids:
            messages.info(request, "No jobs were ticked, so nothing changed.")
        else:
            r = pmp_scan.apply(ids)
            messages.success(request, f"Done: {r['changed']} job{'s' if r['changed'] != 1 else ''} switched to PMP." + (f" {r['skipped']} skipped (already changed)." if r["skipped"] else ""))
        return HttpResponseRedirect(reverse("pmp_scan"))
    return render(request, "core/pmp_scan.html", {**admin.site.each_context(request), "title": "Find PMP jobs", "f": pmp_scan.find()})
