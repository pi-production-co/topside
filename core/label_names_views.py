"""Setup > Fix label names: customers named "Repair" or "Home Solutions" get their real name back (rules in core/label_names.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from . import label_names
from .models import Contact
from .roles import may_hcp_import

SHOW = 300


def label_names_page(request):
    if not (may_hcp_import(request.user) and request.user.has_perm("core.change_contact")):       # bulk change to customers: owner only
        raise PermissionDenied
    if request.method == "POST":
        ids = request.POST.getlist("contact")
        if request.POST.get("action") == "fine":
            n = label_names.mark_fine(ids)
            messages.success(request, f"Left {n} customer{'s' if n != 1 else ''} as they are.") if n else messages.info(request, "Nothing was ticked, so nothing changed.")
        else:
            admin_ = admin.site._registry[Contact]
            n = label_names.rename(ids, user=request.user, log=lambda c, text: admin_.log_change(request, c, text))
            messages.success(request, f"Renamed {n} customer{'s' if n != 1 else ''} to the person's name.") if n else messages.info(request, "Nothing was ticked, so nothing changed.")
        return HttpResponseRedirect(reverse("label_names"))
    groups = label_names.find()
    total = sum(len(g["rows"]) for g in groups)
    shown, budget = [], SHOW
    for g in groups:
        if budget <= 0:
            break
        shown.append({**g, "rows": g["rows"][:budget]})
        budget -= len(shown[-1]["rows"])
    context = {**admin.site.each_context(request), "title": "Fix label names", "groups": shown, "total": total, "shown": sum(len(g["rows"]) for g in shown)}
    return render(request, "core/label_names.html", context)
