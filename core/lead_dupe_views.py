"""Prospects > Find duplicates: review people who appear twice and merge them (rules in core/lead_dupes.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import lead_dupes

SHOW = 50


@never_cache
def dupes_page(request):
    if not request.user.has_perm("core.delete_prospect"):
        raise PermissionDenied
    if request.method == "POST":
        ids = [int(v) for v in request.POST.getlist("member") if v.isdigit()]
        keeper = request.POST.get("keeper", "")
        if not keeper.isdigit() or int(keeper) not in ids or len(ids) < 2:
            messages.error(request, "Tick at least two people in the group and pick which one to keep.")
        else:
            allowed = {p.pk for g in lead_dupes.find() if int(keeper) in {x.pk for x in g["people"]} for p in g["people"]}
            if not set(ids) <= allowed:
                messages.error(request, "That group changed. Refresh the page and try again.")
            else:
                try:
                    r = lead_dupes.merge(int(keeper), ids)
                except ValueError as exc:
                    messages.error(request, str(exc))
                else:
                    messages.success(request, f"Merged {r['merged']} into {r['keeper'].name}. Their calls, emails and notes are now on one record.")
        return HttpResponseRedirect(reverse("lead_duplicates"))
    groups = lead_dupes.find()
    ctx = {**admin.site.each_context(request), "title": "Duplicate prospects", "groups": groups[:SHOW], "total": len(groups)}
    return render(request, "core/lead_dupes.html", ctx)
