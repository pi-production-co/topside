"""Setup > Map locations (see core/map_locations.py). Owner only, like the other Setup tools."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import map_locations as ml
from .roles import may_hcp_import


@never_cache
def map_locations(request):
    if not may_hcp_import(request.user):
        raise PermissionDenied
    if request.method == "POST":
        error = ml.start()
        if error:
            messages.info(request, error)
        return HttpResponseRedirect(reverse("map_locations"))
    s = ml.status()
    context = {**admin.site.each_context(request), "title": "Map locations", "s": s, "missed": ml.missed_properties(),
               "status_url": reverse("map_locations_status")}
    return render(request, "core/map_locations.html", context)


@never_cache
def map_locations_status(request):
    if not may_hcp_import(request.user):
        raise PermissionDenied
    s = ml.status()
    return JsonResponse({k: s[k] for k in ("running", "tried", "found", "total", "located", "missing")} | {"missed": len(s["missed"])})
