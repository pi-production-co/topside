"""Setup > Email inbox, and the web address a mail service can post replies to (rules in core/lead_inbox.py)."""
import hmac
import json

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import lead_inbox
from .models import InboxStatus, LeadEmail


def can_manage(request):
    return request.user.has_perm("core.change_inboxstatus")


@csrf_exempt
@require_POST
def inbound(request, token):
    want = lead_inbox.secret()
    if not want or not hmac.compare_digest(token.encode(), want.encode()):
        raise Http404
    data = request.POST
    if request.content_type == "application/json":
        try:
            data = json.loads(request.body or b"{}")
        except ValueError:
            return JsonResponse({"ok": False}, status=400)

    def pick(*keys):
        return next((str(data.get(k)) for k in keys if data.get(k)), "")
    body = pick("text", "body-plain", "stripped-text", "TextBody", "body") or lead_inbox._html_to_text(pick("html", "body-html", "HtmlBody"))
    rec = lead_inbox.ingest(pick("from", "From", "sender"), pick("subject", "Subject"), body, pick("message_id", "Message-Id", "MessageID", "message-id"))
    return JsonResponse({"ok": True, "stored": bool(rec)})


@never_cache
def inbox_page(request):
    if not can_manage(request):
        raise PermissionDenied
    if request.method == "POST":
        if not lead_inbox.imap_configured():
            messages.error(request, "The mailbox is not connected yet (see the steps on this page).")
        else:
            r = lead_inbox.poll()
            messages.error(request, r["error"]) if r["error"] else messages.success(request, f"Checked the mailbox: {r['found']} new {'reply' if r['found'] == 1 else 'replies'} from leads.")
        return HttpResponseRedirect(reverse("email_inbox"))
    st = InboxStatus.current()
    ctx = {**admin.site.each_context(request), "title": "Email inbox", "imap": lead_inbox.imap_configured(), "hook": lead_inbox.webhook_url(), "has_secret": bool(lead_inbox.secret()),
           "st": st, "total": LeadEmail.objects.count(), "recent": LeadEmail.objects.select_related("prospect")[:8]}
    return render(request, "core/email_inbox.html", ctx)
