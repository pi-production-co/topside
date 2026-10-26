"""Read-only API endpoints and the Setup > API access page (rules in core/api.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

from . import api
from .models import ApiKey


def _err(e):
    r = JsonResponse({"error": e.message}, status=e.status)
    if e.retry_after:
        r["Retry-After"] = str(e.retry_after)
    return r


def _tag(r):
    r["Cache-Control"] = "no-store"
    r["X-Robots-Tag"] = "noindex"
    return r


@csrf_exempt
@never_cache
def api_root(request):
    if request.method not in ("GET", "HEAD"):
        return _tag(JsonResponse({"error": "This API is read-only. Use GET."}, status=405))
    try:
        row = api.authenticate(request.headers.get("Authorization", ""))
    except api.ApiError as e:
        return _tag(_err(e))
    base = request.build_absolute_uri("/api/v1/")
    return _tag(JsonResponse({"name": row.name, "may_read": api.scopes_of(row), "endpoints": {k: base + k + "/" for k in api.scopes_of(row)},
                              "paging": "limit (max 500), after (last id), updated_since (date or time). Money is in cents."}))


@csrf_exempt
@never_cache
def api_resource(request, resource, pk=None):
    if request.method not in ("GET", "HEAD"):
        return _tag(JsonResponse({"error": "This API is read-only. Use GET."}, status=405))
    try:
        row = api.authenticate(request.headers.get("Authorization", ""))
        api.check_scope(row, resource)
        data = api.detail(resource, pk) if pk is not None else api.listing(resource, request.GET)
    except api.ApiError as e:
        return _tag(_err(e))
    return _tag(JsonResponse(data))


def can_manage(request):
    return request.user.has_perm("core.add_apikey")


def can_see(request):
    return can_manage(request)


def keys_page(request):
    if not can_manage(request):
        raise PermissionDenied
    new_key, error = "", ""
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "create":
            try:
                row, new_key = api.make_key(request.POST.get("name"), request.POST.getlist("scopes"), request.user)
            except ValueError as exc:
                error = str(exc)
        elif do == "revoke":
            ApiKey.objects.filter(pk=request.POST.get("id") or 0).update(active=False)
            messages.success(request, "That key is turned off. Anything using it stops working now.")
            return HttpResponseRedirect(reverse("api_keys"))
        else:
            raise Http404
    keys = [{"k": k, "scopes": ", ".join(api.scopes_of(k))} for k in ApiKey.objects.order_by("-active", "-created_at")]
    ctx = {**admin.site.each_context(request), "title": "API access", "keys": keys, "scopes": api.SCOPES, "new_key": new_key, "error": error,
           "base": request.build_absolute_uri("/api/v1/"), "limit": api.RATE}
    return render(request, "core/api_keys.html", ctx)
