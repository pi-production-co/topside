"""The Merge job segments page: review the families of Housecall Pro segments, then merge the ones you tick (see core/job_merge.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from . import job_merge
from .roles import may_hcp_import

SHOW = 100


def merge_jobs_page(request):
    if not may_hcp_import(request.user):                       # it deletes the emptied segment jobs: owner only
        raise PermissionDenied
    if request.method == "POST":
        wanted = {int(v) for v in request.POST.getlist("family") if v.isdigit()}
        done = {"families": 0, "merged": 0, "days": 0, "kept": []}
        for g in job_merge.find():
            if g["parent"].pk in wanted:
                r = job_merge.merge(g["parent"].pk, [j.pk for j in g["children"]])
                done["families"] += 1
                done["merged"] += r["merged"]
                done["days"] += r["days"]
                done["kept"] += r["kept"]
        if not done["families"]:
            messages.info(request, "Nothing was ticked, so nothing changed.")
        else:
            text = f"Done: {done['families']} job{'s' if done['families'] != 1 else ''} now hold {done['days']} day{'s' if done['days'] != 1 else ''} ({done['merged']} extra jobs merged)."
            if done["kept"]:
                text += " Left alone because something on them could not move: " + ", ".join(done["kept"]) + "."
            messages.success(request, text)
        return HttpResponseRedirect(reverse("merge_jobs"))
    families = job_merge.find()
    context = {**admin.site.each_context(request), "title": "Merge job segments", "families": families[:SHOW], "total": len(families),
               "extra": sum(len(g["children"]) for g in families), "shown": min(len(families), SHOW)}
    return render(request, "core/merge_jobs.html", context)
