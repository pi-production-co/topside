"""Calendar feed views: the private .ics links, and the page where a person finds, copies or replaces their link (rules in core/calendar_feed.py)."""
from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import branding, calendar_feed as cf


@never_cache
def feed_ics(request, token, scope="mine"):
    feed = cf.by_token(token)
    if feed is None:
        raise Http404
    everyone = scope == "all"
    if everyone and not cf.can_see_all(feed.user):
        raise Http404
    base = (getattr(settings, "PUBLIC_URL", "") or request.build_absolute_uri("/").rstrip("/"))
    body = cf.build(feed.user, everyone=everyone, host=request.get_host().split(":")[0] or "topside", base_url=base,
                    company=branding.site_title(request))
    cf.touch(feed)
    resp = HttpResponse(body, content_type="text/calendar; charset=utf-8")
    resp["Content-Disposition"] = 'inline; filename="schedule.ics"'
    resp["X-Robots-Tag"] = "noindex, nofollow"
    resp["Referrer-Policy"] = "no-referrer"
    return resp


def feed_page(request):
    if not cf.can_use(request):
        raise PermissionDenied
    if request.method == "POST":
        if request.POST.get("do") == "replace":
            cf.replace_token(request.user)
            messages.success(request, "Your old link has stopped working. Subscribe again with the new one below.")
        return HttpResponseRedirect(reverse("calendar_feed"))
    feed = cf.feed_for(request.user)
    base = (getattr(settings, "PUBLIC_URL", "") or request.build_absolute_uri("/").rstrip("/"))
    mine = base + reverse("calendar_feed_mine", args=[feed.token])
    everyone = base + reverse("calendar_feed_all", args=[feed.token]) if cf.can_see_all(request.user) else ""
    ctx = {**admin.site.each_context(request), "title": "Calendar feed", "mine": mine, "everyone": everyone, "last": feed.last_fetched_at,
           "has_emp": bool(cf.myday.employee_for(request.user)),
           "webcal_mine": "webcal://" + mine.split("://", 1)[1], "webcal_all": ("webcal://" + everyone.split("://", 1)[1]) if everyone else ""}
    return render(request, "core/calendar_feed.html", ctx)
