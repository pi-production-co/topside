"""The customer's copy of a checklist, and the office button that turns its link on or off (rules in core/checklist_share.py)."""
import mimetypes

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import branding, checklists, cloud, myday
from . import checklist_share as share
from .checklist_views import _address, _when
from .estimate_views import _public
from .models import Job, JobChecklist


def can_share(user):
    return user.has_perm("core.change_jobchecklist")


@require_POST
def checklist_share(request, pk):
    """Office side of the customer link: turn it on, replace it with a new address, or turn it off."""
    cl = get_object_or_404(JobChecklist.objects.select_related("job"), pk=pk)
    if not can_share(request.user) or not checklists.can_view(request.user, cl.job):
        raise PermissionDenied
    log = admin.site._registry[Job].log_change
    action = request.POST.get("action")
    if action == "on":
        share.turn_on(cl)
        log(request, cl.job, f'Customer link turned on for the checklist "{cl.name}".')
        messages.success(request, "The customer link is on. Copy it and send it to the customer.")
    elif action == "new":
        share.new_token(cl)
        log(request, cl.job, f'Customer link replaced for the checklist "{cl.name}".')
        messages.success(request, "New link made. The old link no longer works.")
    elif action == "off":
        share.turn_off(cl)
        log(request, cl.job, f'Customer link turned off for the checklist "{cl.name}".')
        messages.success(request, "The customer link is off. It no longer opens.")
    else:
        messages.error(request, "That button was not understood.")
    return HttpResponseRedirect(reverse("checklist_page", args=[cl.pk]) + "#cl-share")


def _gone(request):
    brand = branding.current(request)
    company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
    return _public(request, render(request, "core/checklist_public.html", {"gone": True, "company": company, "phone": brand.company_phone,
                                                                           "color": brand.primary_color or branding.STOCK_COLOR}, status=404))


@never_cache
@require_http_methods(["GET", "HEAD"])
def checklist_public(request, token):
    """The customer's page (no login: the long random address is the key)."""
    cl = share.find(token)
    if cl is None:
        return _gone(request)
    brand = branding.current(request)
    p = checklists.progress(cl)
    today = timezone.localdate()
    context = {
        "gone": False, "company": branding.site_title(request), "phone": brand.company_phone, "color": brand.primary_color or branding.STOCK_COLOR,
        "logo": branding._url(brand.logo), "cl": cl, "address": _address(cl.job), "rows": share.public_rows(cl, _when), "progress": p,
        "date_line": f"{today:%B} {today.day}, {today.year}", "finished": _when(cl.completed_at) if p["complete"] else "",
    }
    return _public(request, render(request, "core/checklist_public.html", context))


@never_cache
@require_http_methods(["GET", "HEAD"])
def checklist_public_photo(request, token, item):
    """One picture from this checklist only, for the customer's page. Sent from the server's disk, or as a short-lived private link when photos are in R2."""
    cl = share.find(token)
    if cl is None:
        raise Http404
    f = share.photo_file(cl, item, thumb="thumb" in request.GET)
    if not f:
        raise Http404
    if cloud.active():
        store = cloud.storage()
        if store.exists(f.name):
            resp = HttpResponseRedirect(store.signed_url(f.name, expire=900, content_type="image/jpeg"))
            return _public(request, resp)
    try:
        fh = f.open("rb")
    except (FileNotFoundError, OSError):
        raise Http404
    ctype = mimetypes.guess_type(f.name)[0] or "image/jpeg"
    if not ctype.startswith("image/") or ctype == "image/svg+xml":
        raise Http404
    return _public(request, FileResponse(fh, content_type=ctype))
