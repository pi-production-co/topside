"""The printable estimate page and the email button (see core/estimates.py for the rules)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import send_link, branding, estimate_share as share, estimates, esign
from .models import Estimate


def _estimate(pk):
    return get_object_or_404(Estimate.objects.select_related("job__primary_contact", "job__site"), pk=pk)


def _may_view(user):
    return user.has_perm("core.view_estimate") or user.has_perm("core.change_estimate")


def _back(pk, only):
    return reverse("estimate_print", args=[pk]) + ("?only=1" if only else "")


def estimate_print(request, pk):
    est = _estimate(pk)
    if not _may_view(request.user):
        raise PermissionDenied
    only = request.GET.get("only") == "1"
    doc = estimates.build(est, request, only)
    can_email = request.user.has_perm("core.change_estimate")
    info = share.summary(est)
    context = {
        "share": info,
        "share_url": share.public_url(est, request) if info["live"] else "",
        "share_only": est.share_only,
        "share_text": f"Hi {(est.job.primary_contact.name or '').split(' ')[0] or 'there'}, here is your roof estimate: {share.public_url(est, request)}" if info["live"] else "",
        **admin.site.each_context(request),
        "doc": doc,
        "only": only,
        "title": f"Estimate {doc['number']}",
        "job_url": reverse("admin:core_job_change", args=[est.job_id]) if request.user.has_perm("core.view_job") or request.user.has_perm("core.change_job") else "",
        "edit_url": reverse("admin:core_estimate_change", args=[est.pk]) if request.user.has_perm("core.change_estimate") else "",
        "can_email": can_email,
        "sl": send_link.form_context("estimate", est, request, show_email=False) if can_email and info["live"] else None, "next_url": request.get_full_path(),
        "email_ready": estimates.email_ready(),
        "to": doc["customer_email"],
        "subject": estimates.default_subject(doc),
        "message": estimates.default_message(doc),
        "flash": list(messages.get_messages(request)),
    }
    return render(request, "core/estimate_print.html", context)


@require_POST
def estimate_share(request, pk):
    """Office side of the customer link: make it live (marks a draft Sent), or replace it with a new address."""
    est = _estimate(pk)
    if not request.user.has_perm("core.change_estimate"):
        raise PermissionDenied
    only = request.POST.get("only") == "1"
    action = request.POST.get("action")
    if action == "live":
        changed = share.make_live(est, only)
        share.ensure_token(est)
        admin.site._registry[Estimate].log_change(request, est, "Customer link made live.")
        messages.success(request, "The customer link is live." + (" The estimate is now marked Sent." if changed else ""))
    elif action == "new":
        share.new_token(est)
        admin.site._registry[Estimate].log_change(request, est, "Customer link replaced.")
        messages.success(request, "New link made. The old link no longer works.")
    else:
        messages.error(request, "That button was not understood.")
    return HttpResponseRedirect(_back(pk, only))


# --------------------------------------------------------------------------
# The customer's page (no login: the long random address is the key)
# --------------------------------------------------------------------------
def _public(request, response):
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Referrer-Policy"] = "same-origin"      # not no-referrer: that makes browsers send Origin: null on form posts, which Django rejects
    return response


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def estimate_public(request, token):
    est = share.find(token)
    brand = branding.current(request)
    if est is None:
        company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
        return _public(request, render(request, "core/estimate_public.html", {"gone": True, "company": company, "phone": brand.company_phone, "color": brand.primary_color or branding.STOCK_COLOR}, status=404))
    if request.method == "POST":
        action = request.POST.get("action")
        ip = share.client_ip(request)
        try:
            if action == "accept":
                sign = esign.read_post(request.POST, request, brand.require_signature)
                share.accept(est, request.POST.get("option"), request.POST.get("name"), request.POST.get("agree") == "1", ip=ip, brand=brand, sign=sign)
                messages.success(request, "Thank you! Your acceptance was received. We'll be in touch soon to schedule the work.")
            elif action == "decline":
                share.decline(est, request.POST.get("reason"), ip=ip, brand=brand)
                messages.success(request, "Thank you for letting us know.")
            elif action == "ask":
                share.ask(est, request.POST.get("message"), request.POST.get("name"), request.POST.get("reply_to"))
                messages.success(request, "Your question was sent. We'll get back to you soon.")
            else:
                messages.error(request, "That button was not understood.")
        except (share.ShareError, esign.SignError) as exc:
            messages.error(request, str(exc))
        return _public(request, HttpResponseRedirect(reverse("estimate_public", args=[token])))
    if request.method == "GET":
        share.record_view(est, request)
    est = Estimate.objects.select_related("job__primary_contact", "job__site").get(pk=est.pk)
    doc = estimates.build(est, request, only=est.share_only)
    current, accepted = share.state(est, brand)
    context = {
        "doc": doc, "company": doc["company"], "phone": doc["phone"], "color": doc["color"], "state": current,
        "accepted": next((o for o in doc["options"] if accepted and o["id"] == accepted.pk), None),
        "accepted_name": accepted.decided_name if accepted else "", "accepted_on": share._when(accepted.accepted_at) if accepted else "",
        "flash": list(messages.get_messages(request)), "token": token, "require_signature": brand.require_signature,
        "default_option": doc["options"][0]["id"] if len(doc["options"]) == 1 else "",
    }
    return _public(request, render(request, "core/estimate_public.html", context))


@require_POST
def estimate_email(request, pk):
    est = _estimate(pk)
    if not request.user.has_perm("core.change_estimate"):
        raise PermissionDenied
    only = request.POST.get("only") == "1"
    to = request.POST.get("to", "")
    try:
        sent = estimates.send_email(est, to, request.POST.get("subject", ""), request.POST.get("message", ""),
                                    user=request.user, request=request, only=only)
    except estimates.EmailError as exc:
        messages.error(request, str(exc))
    else:
        for e in sent:
            admin.site._registry[Estimate].log_change(request, e, f"Emailed to {to.strip()}.")
        messages.success(request, f"Emailed to {to.strip()}. It's saved on the job's communications.")
    return HttpResponseRedirect(_back(pk, only))
