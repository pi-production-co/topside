"""Setup > Close out old imported jobs: review what qualifies (core/closeout.py), then close out the ones you tick."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from . import closeout
from .roles import may_hcp_import

SHOW = 300


def closeout_page(request):
    if not may_hcp_import(request.user):                      # a bulk stage change: owner only, like the other import tools
        raise PermissionDenied
    if request.method == "POST":
        n = closeout.close_out(request.POST.getlist("job"), user=request.user)
        if n:
            messages.success(request, f"Closed out {n} job{'s' if n != 1 else ''}. They are in the \"{closeout.STAGE_LABEL}\" stage; move one to any other stage to bring it back.")
        else:
            messages.info(request, "Nothing was ticked, so nothing changed.")
        return HttpResponseRedirect(reverse("closeout"))
    found = closeout.find()
    rows = found["rows"]
    context = {**admin.site.each_context(request), "title": "Close out old imported jobs", "rows": rows[:SHOW], "total": len(rows),
               "shown": min(len(rows), SHOW), "found": found, "quiet_days": closeout.QUIET_DAYS}
    return render(request, "core/closeout.html", context)
