"""Setup > Email inbox, and the web address a mail service can post replies to (rules in core/lead_inbox.py)."""
import hmac
import json

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from django.core.exceptions import RequestDataTooBig

from . import lead_inbox, measurement_inbox
from .models import Employee, InboxStatus, LeadEmail, MailboxLink

MAX_INBOUND = 40 * 1024 * 1024        # the biggest post accepted at the inbound address (an email with a roof report PDF or two)


def can_manage(request):
    return request.user.has_perm("core.change_inboxstatus")


@csrf_exempt
@require_POST
def inbound(request, token):
    want = lead_inbox.secret()
    if not want or not hmac.compare_digest(token.encode(), want.encode()):
        raise Http404
    try:
        declared = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        declared = 0
    if declared > MAX_INBOUND:
        return JsonResponse({"ok": False, "error": "too large"}, status=413)
    files = []
    try:
        data = request.POST
        files = list(request.FILES.values())
    except RequestDataTooBig:                                      # a very large text field (a whole email posted as one field): refused rather than guessed at
        return JsonResponse({"ok": False, "error": "too large"}, status=413)
    if request.content_type == "application/json":
        try:
            data = json.loads(request.read(MAX_INBOUND + 1) or b"{}")           # read directly: attachments inside the JSON are bigger than the usual limit on text fields
        except ValueError:
            return JsonResponse({"ok": False}, status=400)
        if not isinstance(data, dict):
            return JsonResponse({"ok": False}, status=400)

    def pick(*keys):
        return next((str(data.get(k)) for k in keys if data.get(k)), "")
    body = pick("text", "body-plain", "stripped-text", "TextBody", "body") or lead_inbox._html_to_text(pick("html", "body-html", "HtmlBody"))
    sender, subject, mid = pick("from", "From", "sender"), pick("subject", "Subject"), pick("message_id", "Message-Id", "MessageID", "message-id")
    rec = lead_inbox.ingest(sender, subject, body, mid)
    out = {"ok": True, "stored": bool(rec)}
    try:                                                           # roof measurement report PDFs (core/measurement_inbox.py); never allowed to break taking in a reply
        reports = measurement_inbox.from_inbound(files, data.get("Attachments") or data.get("attachments") or [], pick("raw", "RawEmail", "raw_email", "email"), sender, subject, mid)
    except Exception:                                              # noqa: BLE001
        reports = 0
    if reports:
        out["reports"] = reports
    return JsonResponse(out)


@never_cache
def inbox_page(request):
    if not can_manage(request):
        raise PermissionDenied
    if request.method == "POST" and request.POST.get("save_mailboxes"):
        lead_inbox.sync_links({int(v) for v in request.POST.getlist("mailbox") if v.isdigit()})
        messages.success(request, "Saved. Topside will start reading those mailboxes at the next check.")
        return HttpResponseRedirect(reverse("email_inbox"))
    if request.method == "POST":
        if not (lead_inbox.imap_configured() or lead_inbox.graph_configured()):
            messages.error(request, "No mailbox is connected yet (see the steps on this page).")
        else:
            r = lead_inbox.poll()
            messages.error(request, r["error"]) if r["error"] else messages.success(request, f"Checked the mailbox: {r['found']} new {'reply' if r['found'] == 1 else 'replies'} from leads.")
        return HttpResponseRedirect(reverse("email_inbox"))
    st = InboxStatus.current()
    links = {l.employee_id or 0: l for l in MailboxLink.objects.all()}
    from . import branding
    rows = []
    co = (branding.current().company_email or "").strip()
    if co:
        rows.append({"id": 0, "name": "Company mailbox", "address": co, "link": links.get(0)})
    for e in Employee.objects.filter(active=True).order_by("name"):
        a = (e.email or (e.user.email if e.user_id else "") or "").strip()
        rows.append({"id": e.pk, "name": e.name, "address": a, "link": links.get(e.pk)})
    ctx = {**admin.site.each_context(request), "title": "Email inbox", "graph": lead_inbox.graph_configured(), "rows": rows, "imap": lead_inbox.imap_configured(), "hook": lead_inbox.webhook_url(), "has_secret": bool(lead_inbox.secret()),
           "st": st, "total": LeadEmail.objects.count(), "recent": LeadEmail.objects.select_related("prospect")[:8]}
    return render(request, "core/email_inbox.html", ctx)
