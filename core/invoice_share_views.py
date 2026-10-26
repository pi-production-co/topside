"""The customer's invoice page, and the office buttons that make, replace and email its link (rules in core/invoice_share.py)."""
from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import branding, invoices, qbo_invoices, stripe_pay
from . import invoice_share as share
from .estimate_views import _public
from .models import Invoice


def _back(pk):
    return reverse("invoice_print", args=[pk])


@require_POST
def invoice_share(request, pk):
    """Office side of the customer link: make it live (marks a draft Sent), or replace it with a new address."""
    inv = get_object_or_404(Invoice, pk=pk)
    if not request.user.has_perm("core.change_invoice"):
        raise PermissionDenied
    action = request.POST.get("action")
    if action == "live":
        try:
            changed = share.make_live(inv)
        except share.InvoiceLinkError as exc:
            messages.error(request, str(exc))
        else:
            admin.site._registry[Invoice].log_change(request, inv, "Customer link made live.")
            messages.success(request, "The customer link is live." + (" The invoice is now marked Sent." if changed else ""))
            _qbo_note(request, inv)
    elif action == "new":
        if inv.status == Invoice.Status.VOID:
            messages.error(request, "This invoice is void, so it has no customer link.")
        else:
            share.new_token(inv)
            admin.site._registry[Invoice].log_change(request, inv, "Customer link replaced.")
            messages.success(request, "New link made. The old link no longer works.")
    else:
        messages.error(request, "That button was not understood.")
    return HttpResponseRedirect(_back(pk))


@require_POST
def invoice_email_link(request, pk):
    inv = get_object_or_404(Invoice, pk=pk)
    if not request.user.has_perm("core.change_invoice"):
        raise PermissionDenied
    to = request.POST.get("to", "")
    try:
        share.send_link(inv, to, request.POST.get("subject", ""), request.POST.get("message", ""), request=request)
    except share.InvoiceLinkError as exc:
        messages.error(request, str(exc))
    else:
        admin.site._registry[Invoice].log_change(request, inv, f"Link emailed to {to.strip()}.")
        messages.success(request, f"Emailed to {to.strip()}. It's saved on the job's communications.")
        _qbo_note(request, inv)
    return HttpResponseRedirect(_back(pk))


def _qbo_note(request, inv):
    """After an invoice goes to the customer, say plainly if it did not reach QuickBooks (the customer's link works either way)."""
    if not qbo_invoices.ready():
        return
    inv.refresh_from_db()
    if inv.qbo_id:
        messages.success(request, "It is in QuickBooks too.")
    else:
        messages.warning(request, "The customer has it, but it is not in QuickBooks yet" + (f" ({inv.qbo_error})" if inv.qbo_error else "") + ". Use Send to QuickBooks to try again.")


@require_POST
def invoice_qbo(request, pk):
    """The office's Send / Update / Void in QuickBooks buttons."""
    inv = get_object_or_404(Invoice, pk=pk)
    if not request.user.has_perm("core.change_invoice"):
        raise PermissionDenied
    action = request.POST.get("action")
    if action == "send":
        result = qbo_invoices.push(inv, force=True)
    elif action == "void":
        result = qbo_invoices.void(inv)
    else:
        messages.error(request, "That button was not understood.")
        return HttpResponseRedirect(_back(pk))
    if result["ok"]:
        if result["action"] not in ("unchanged", "skipped"):
            admin.site._registry[Invoice].log_change(request, inv, f"QuickBooks: {result['message']}")
        messages.success(request, result["message"])
    else:
        messages.error(request, result["message"])
    return HttpResponseRedirect(_back(pk))


def _gone(request):
    brand = branding.current(request)
    company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
    return _public(request, render(request, "core/invoice_public.html", {"gone": True, "company": company, "phone": brand.company_phone,
                                                                        "color": brand.primary_color or branding.STOCK_COLOR}, status=404))


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def invoice_public(request, token):
    """The customer's page (no login: the long random address is the key)."""
    inv = share.find(token)
    if inv is None:
        return _gone(request)
    if request.method == "POST":
        try:
            action = request.POST.get("action")
            if action in ("stripe_card", "stripe_ach"):
                try:
                    url = stripe_pay.create_checkout(inv, action.split("_", 1)[1], request.build_absolute_uri(reverse("invoice_public", args=[token])))
                except stripe_pay.StripeError as exc:
                    messages.error(request, f"We could not start the payment: {exc} You can also call the office to pay.")
                    return _public(request, HttpResponseRedirect(reverse("invoice_public", args=[token])))
                return HttpResponseRedirect(url)
            if action == "pay" and share.pay_online_ready():
                share.demo_pay(inv)
                messages.success(request, "Thank you! Your payment was received.")
            else:
                messages.error(request, "That button was not understood.")
        except share.InvoiceLinkError as exc:
            messages.error(request, str(exc))
        return _public(request, HttpResponseRedirect(reverse("invoice_public", args=[token])))
    if request.method == "GET":
        share.record_view(inv, request)
    doc = invoices.build(inv, request)
    context = {
        "doc": doc, "company": doc["company"], "phone": doc["phone"], "color": doc["color"], "token": token,
        "flash": list(messages.get_messages(request)),
        "can_pay": share.pay_online_ready() and doc["state"] in ("due", "overdue"),
        "pay_url": "" if stripe_pay.options(inv) else share.pay_url(inv),
        "stripe_options": stripe_pay.options(inv) if doc["state"] in ("due", "overdue") else [],
        "back_from_pay": request.GET.get("paid") == "1",
        "demo": bool(getattr(settings, "DEMO_MODE", False)),
    }
    return _public(request, render(request, "core/invoice_public.html", context))
