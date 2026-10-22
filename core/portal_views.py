"""The customer's one link to a job (r179): the public page, and the on/new/off buttons on the job page. Rules in core/portal.py."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_http_methods

from . import branding, portal
from .models import Job


def _public(response):
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Referrer-Policy"] = "same-origin"
    return response


@never_cache
@require_http_methods(["GET", "HEAD"])
def portal_public(request, token):
    brand = branding.current(request)
    company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
    color = brand.primary_color or branding.STOCK_COLOR
    job = portal.find(token)
    if job is None:
        return _public(render(request, "core/portal_public.html", {"gone": True, "company": company, "phone": brand.company_phone, "color": color}, status=404))
    ctx = {"gone": False, "company": branding.site_title(request), "phone": brand.company_phone, "email": brand.company_email, "color": color, "logo": branding._url(brand.logo),
           "address": job.site.address, "customer": job.primary_contact.name, "data": portal.view(job)}
    return _public(render(request, "core/portal_public.html", ctx))


@require_POST
def portal_action(request, pk):
    job = get_object_or_404(Job, pk=pk)
    if not request.user.has_perm("core.change_job"):
        raise PermissionDenied
    act = request.POST.get("action")
    if act == "on":
        portal.turn_on(job)
        messages.success(request, "The customer portal link is on.")
    elif act == "new":
        portal.new_token(job)
        messages.success(request, "Made a new portal link. The old one no longer works.")
    elif act == "off":
        portal.turn_off(job)
        messages.success(request, "The customer portal link is off.")
    else:
        raise Http404
    admin.site._registry[Job].log_change(request, job, f"Customer portal link: {act}.")
    return HttpResponseRedirect(reverse("job_overview", args=[job.pk]) + "#jo-portal")
