"""Cleanup > Review job types: filter the jobs, look at the suggestions, apply work type and customer type in bulk (core/job_class.py)."""
from urllib.parse import urlencode

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import job_class as jc
from .models import Job

KEYS = ("show", "jtype", "work", "customer", "q", "words", "min", "max", "year")


def may_review(user):
    from .roles import is_executive
    return user.has_perm("core.change_job") and not is_executive(user)


def _query(source):
    return {k: (source.get(k) or "").strip() for k in KEYS if (source.get(k) or "").strip()}


def _int_list(values):
    out = []
    for v in values:
        if str(v).isdigit():
            out.append(int(v))
    return out


@never_cache
def review_job_types(request):
    if not may_review(request.user):
        raise PermissionDenied
    here = reverse("review_job_types")
    if request.method == "POST":
        q = _query(request.POST)
        back = here + (f"?{urlencode(q)}" if q else "")
        if request.POST.get("page", "").isdigit():
            back += ("&" if q else "?") + "page=" + request.POST["page"]
        action = request.POST.get("do")
        try:
            if action == "rows":
                ids = _int_list(request.POST.getlist("pick"))
                n = jc.apply_rows([(i, request.POST.get(f"work_{i}"), request.POST.get(f"cust_{i}")) for i in ids])
                messages.success(request, f"{n} job{'' if n == 1 else 's'} updated." if ids else "Tick the jobs to save first.")
            elif action == "bulk":
                ids = _int_list(request.POST.getlist("pick"))
                if not ids:
                    raise jc.ReviewError("Tick the jobs to change first.")
                n = jc.apply_bulk(ids, request.POST.get("bulk_work"), request.POST.get("bulk_cust"))
                messages.success(request, f"{n} job{'' if n == 1 else 's'} updated.")
            elif action == "bulk_all":
                n = jc.apply_bulk_all(jc.filters_from(q), request.POST.get("bulk_work"), request.POST.get("bulk_cust"), only_blank=request.POST.get("overwrite") != "1")
                messages.success(request, f"{n} job{'' if n == 1 else 's'} updated (every job that matches the filters).")
            elif action == "sure":
                n = jc.apply_sure(jc.filters_from(q))
                messages.success(request, f"{n} job{'' if n == 1 else 's'} filled in from the job type.")
            else:
                raise jc.ReviewError("That button was not understood. Refresh the page.")
        except jc.ReviewError as exc:
            messages.error(request, str(exc))
        return HttpResponseRedirect(back)

    error, f, rows, page = None, None, [], None
    try:
        f = jc.filters_from(request.GET)
    except jc.ReviewError as exc:
        error = str(exc)
        f = jc.filters_from({})
    if error:
        messages.error(request, error)
    jobs = jc.matching(f)
    page = Paginator(jobs, jc.PAGE).get_page(request.GET.get("page"))
    notes = jc.descriptions_for([j.pk for j in page.object_list])
    for j in page.object_list:
        w, c, why = jc.suggest(j.job_type, notes.get(j.pk, []))
        rows.append({
            "job": j, "sw": w if not j.work_type else "", "sc": c if not j.customer_type else "", "why": why if (not j.work_type or not j.customer_type) else "",
            "work": j.work_type or w, "cust": j.customer_type or c,
        })
    keep = urlencode(_query(request.GET))
    ctx = {
        **admin.site.each_context(request), "title": "Review job types", "f": f, "rows": rows, "page": page, "total": page.paginator.count,
        "counts": jc.counts(), "job_types": list(Job.JobType.choices), "works": list(Job.WorkType.choices), "customers": list(Job.CustomerType.choices),
        "years": jc.year_choices(), "keep": keep, "sure_url": here, "max_bulk": jc.MAX_BULK,
        "labels": {"work": dict(Job.WorkType.choices), "cust": dict(Job.CustomerType.choices)},
        "q": _query(request.GET),
    }
    return render(request, "core/review_job_types.html", ctx)
