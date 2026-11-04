"""The 'Put estimators back' page (r273): see core/estimator_fix.py."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from . import estimator_fix
from .roles import may_estimator_fix


def estimator_fix_page(request):
    if not may_estimator_fix(request.user):
        raise PermissionDenied
    if request.method == "POST":
        picks = {}
        for key, value in request.POST.items():
            if key.startswith("pick_") and key[5:].isdigit() and value.isdigit():
                picks[int(key[5:])] = int(value)
        everyone = bool(request.POST.get("all_clear"))
        if not everyone and not picks:
            messages.info(request, "Nothing was chosen, so nothing changed.")
        else:
            r = estimator_fix.apply(everyone_clear=everyone, picks=picks)
            messages.success(request, f"Done: the estimator was filled in on {r['changed']} job{'s' if r['changed'] != 1 else ''}."
                                      + (f" {r['skipped']} skipped (already had one, or the choice no longer fits)." if r["skipped"] else ""))
        return HttpResponseRedirect(reverse("estimator_fix"))
    return render(request, "core/estimator_fix.html", {**admin.site.each_context(request), "title": "Put estimators back", "f": estimator_fix.find()})
