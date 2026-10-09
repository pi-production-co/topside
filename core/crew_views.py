"""Match visits to crews: preview what would change, then apply (see core/crew_match.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from . import crew_match


def _guard(request):
    if not request.user.has_perm("core.change_scheduleentry"):
        raise PermissionDenied


def crew_match_page(request):
    _guard(request)
    if request.method == "POST":
        scope = request.POST.get("scope", "upcoming")
        done = crew_match.apply(scope)
        n = done["exact"] + done["partial"]
        if n:
            messages.success(request, f"Done: {n} visit{'s' if n != 1 else ''} now show{'s' if n == 1 else ''} under a crew "
                                      f"({done['exact']} whole-crew, {done['partial']} with named people kept).")
        else:
            messages.info(request, "Nothing needed changing.")
        return HttpResponseRedirect(f"{reverse('crew_match')}?scope={scope}")
    found = crew_match.find(request.GET.get("scope", "upcoming"))
    rows = []
    for cid, crew in found["crews"].items():
        e, p = len(found["exact"].get(cid, [])), len(found["partial"].get(cid, []))
        if e or p:
            rows.append({"crew": crew, "exact": e, "partial": p})
    context = {**admin.site.each_context(request), "title": "Match visits to crews", "f": found, "rows": rows, "scopes": crew_match.SCOPES,
               "total": sum(r["exact"] + r["partial"] for r in rows), "crews_url": reverse("admin:core_crew_changelist")}
    return render(request, "core/crew_match.html", context)
