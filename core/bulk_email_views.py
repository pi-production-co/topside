"""Email a chosen set of leads with one saved email (r248). Reached from the Prospects page action "Email these leads...".

Each email goes out one by one through the same path as "Send this email" on a lead's page: it carries the company address and an unsubscribe link,
skips anyone who unsubscribed or has no email, and is written to the lead's history. At most MAX_BULK per go.
"""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import estimates, snippets
from .models import Prospect, Snippet

MAX_BULK = 100


def _split(ids):
    leads = list(Prospect.objects.filter(pk__in=ids).order_by("name"))
    ok = [p for p in leads if p.email and not p.email_opt_out]
    return leads, ok


@never_cache
def bulk_email(request):
    if not request.user.has_perm("core.change_prospect"):
        raise PermissionDenied
    ids = request.session.get("bulk_email_ids") or []
    if not ids:
        messages.error(request, "Pick some leads on the Prospects page first.")
        return HttpResponseRedirect(reverse("admin:core_prospect_changelist"))
    leads, ok = _split(ids)
    choices = list(Snippet.objects.filter(active=True, kind=Snippet.Kind.EMAIL).order_by("position", "name"))
    if request.method == "POST":
        sn = next((s for s in choices if str(s.pk) == request.POST.get("snippet")), None)
        if not sn:
            messages.error(request, "Pick which email to send.")
        elif not estimates.email_ready():
            messages.error(request, "Email is not set up on the server yet.")
        else:
            sent = failed = 0
            for p in ok[:MAX_BULK]:
                try:
                    snippets.send_email(sn, p, request.user)
                    sent += 1
                except snippets.SnippetError:
                    failed += 1
            request.session.pop("bulk_email_ids", None)
            skipped = len(leads) - len(ok)
            messages.success(request, f"Emailed {sent} lead{'s' if sent != 1 else ''}." + (f" {skipped} skipped (no email or unsubscribed)." if skipped else "") + (f" {failed} could not be sent." if failed else "")
                             + (f" Only the first {MAX_BULK} were sent." if len(ok) > MAX_BULK else ""))
            return HttpResponseRedirect(reverse("admin:core_prospect_changelist"))
    ctx = {**admin.site.each_context(request), "title": "Email these leads", "total": len(leads), "ok": len(ok), "skipped": len(leads) - len(ok), "choices": choices,
           "sample": [p.name for p in ok[:8]], "limit": MAX_BULK, "ready": estimates.email_ready()}
    return render(request, "core/bulk_email.html", ctx)
