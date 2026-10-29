"""Two-way texting: Twilio's incoming-text webhook and the Texts page (rules in core/texting.py)."""
import logging

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import calls, sms, texting
from .models import CallSettings, Prospect, TextMessage

log = logging.getLogger(__name__)
EMPTY = "<?xml version=\"1.0\" encoding=\"UTF-8\"?><Response></Response>"


def can_text(request):
    u = request.user
    return u.has_perm("core.change_prospect") or u.has_perm("core.change_job")


@csrf_exempt
def incoming(request):
    """Twilio: 'A message comes in'. Signed by Twilio; always answers with an empty reply so Twilio sends nothing itself."""
    if request.method != "POST":
        return HttpResponse(status=405)
    if not calls.valid_signature(request):
        log.warning("Text webhook refused (bad signature)")
        return HttpResponse(status=403)
    try:
        texting.ingest(request.POST.get("From", ""), request.POST.get("Body", ""), request.POST.get("MessageSid", ""), request.POST.get("NumMedia", "0"))
    except Exception:                                            # noqa: BLE001
        log.exception("Incoming text failed")
    return HttpResponse(EMPTY, content_type="text/xml")


@never_cache
def texts_page(request):
    if not can_text(request):
        raise PermissionDenied
    s = CallSettings.current()
    ctx = {**admin.site.each_context(request), "title": "Texts", "threads": texting.threads(), "sending": s.texting and sms.configured(),
           "webhook": texting_webhook(request)}
    return render(request, "core/texts.html", ctx)


def texting_webhook(request=None):
    return calls.base_url(request) + "/sms/incoming/"


@never_cache
def thread_page(request, number):
    if not can_text(request):
        raise PermissionDenied
    phone = sms.normalize("+" + number if len(number) > 10 else number)
    if not phone or not TextMessage.objects.filter(phone=phone).exists():
        raise Http404
    if request.method == "POST":
        try:
            texting.send(request.user, phone, request.POST.get("body", ""))
            messages.success(request, "Sent.")
        except texting.TextError as exc:
            messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("text_thread", args=[texting.digits(phone)]))
    texting.mark_seen(phone)
    name, kind, link = texting.label(phone)
    msgs = list(TextMessage.objects.filter(phone=phone).select_related("employee").order_by("created_at", "id"))
    s = CallSettings.current()
    block = texting.consent_block(phone)
    from types import SimpleNamespace
    from . import snippets as sn
    from .models import Snippet
    person = Prospect.objects.filter(phone=phone).first() or SimpleNamespace(name=name, address="")
    canned = [{"name": s.name, "body": sn.render(s, person, user=request.user)[1]} for s in Snippet.objects.filter(active=True, kind=Snippet.Kind.TEXT)]
    ctx = {**admin.site.each_context(request), "title": f"Texts with {name}", "canned": canned, "name": name, "kind": kind, "link": link, "phone": phone, "msgs": msgs,
           "can_send": s.texting and sms.configured(), "off": not s.texting, "unready": s.texting and not sms.configured(), "held": block,
           "can_add": not kind, "phone_digits": texting.digits(phone), "limit": texting.MAX_LENGTH}
    return render(request, "core/text_thread.html", ctx)


@require_POST
def add_lead(request, number):
    """Turn an unknown number that texted us into a lead."""
    if not request.user.has_perm("core.add_prospect"):
        raise PermissionDenied
    phone = sms.normalize("+" + number if len(number) > 10 else number)
    if not phone or texting.people(phone) != ([], []):
        raise Http404
    name = (request.POST.get("name") or "").strip()[:200] or phone
    p = Prospect.objects.create(name=name, phone=phone, source="Text message", sequence_stopped=True)
    TextMessage.objects.filter(phone=phone, prospect__isnull=True, contact__isnull=True).update(prospect=p)
    messages.success(request, f"{name} is now a lead.")
    return HttpResponseRedirect(reverse("text_thread", args=[texting.digits(phone)]))
