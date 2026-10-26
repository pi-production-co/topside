"""Stripe: the webhook Stripe calls, and Setup > Online payments (rules in core/stripe_pay.py)."""
import logging

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

from . import card_fee, stripe_pay as sp
from .models import StripeSettings

log = logging.getLogger(__name__)


@csrf_exempt
def stripe_webhook(request):
    if request.method != "POST":
        return HttpResponse(status=405)
    try:
        event = sp.verify(request.body, request.headers.get("Stripe-Signature", ""))
    except sp.BadSignature as exc:
        log.warning("Stripe webhook refused: %s", exc)
        return HttpResponse(status=400)
    try:
        result = sp.handle(event)
    except Exception:                                    # noqa: BLE001  a 500 makes Stripe send it again later
        log.exception("Stripe webhook could not be handled: %s", event.get("id"))
        return HttpResponse(status=500)
    return JsonResponse({"result": result})


def can_manage(request):
    return request.user.has_perm("core.change_stripesettings")


@never_cache
def settings_page(request):
    if not can_manage(request):
        raise PermissionDenied
    s = StripeSettings.current()
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "save":
            s.enabled = bool(request.POST.get("enabled"))
            s.allow_card = bool(request.POST.get("allow_card"))
            s.allow_ach = bool(request.POST.get("allow_ach"))
            s.pass_card_fee = bool(request.POST.get("pass_card_fee"))
            s.save()
            if s.enabled and not sp.ready():
                messages.warning(request, "Saved, but customers will not see the Stripe buttons yet: the keys are missing on the server, or neither card nor bank is ticked.")
            else:
                messages.success(request, "Saved.")
        elif do == "test":
            try:
                messages.success(request, "Connected to Stripe: " + sp.test_connection())
            except sp.StripeError as exc:
                messages.error(request, f"Could not connect: {exc}")
        return HttpResponseRedirect(reverse("stripe_settings"))
    pct = card_fee.pct()
    ctx = {**admin.site.each_context(request), "title": "Online payments", "s": s, "mode": sp.mode(), "has_key": bool(sp.secret_key()), "has_hook": bool(sp.webhook_secret()),
           "ready": sp.ready(), "webhook": sp.webhook_address(request), "pct": card_fee.pct_text(pct) if pct else ""}
    return render(request, "core/stripe_settings.html", ctx)
