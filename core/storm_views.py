"""The Storm texts page and batch review (r275): see core/storms.py."""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone

import json

from . import storms, texting
from .models import StormBatch, StormEvent, StormSettings, TextMessage
from .roles import may_storm_settings, may_storms


def storm_page(request):
    if not may_storms(request.user):
        raise PermissionDenied
    s = StormSettings.current()
    if request.method == "POST":
        if not may_storm_settings(request.user):
            raise PermissionDenied
        try:
            s.enabled = bool(request.POST.get("enabled"))
            s.include_tornado = bool(request.POST.get("include_tornado"))
            s.state = (request.POST.get("state") or "AR").strip().upper()[:2]
            s.min_hail_in = Decimal(request.POST.get("min_hail_in") or "1")
            s.min_wind_mph = int(request.POST.get("min_wind_mph") or 60)
            s.batch_cap = max(1, min(int(request.POST.get("batch_cap") or 500), 1000))
            s.send_from_hour = max(0, min(int(request.POST.get("send_from_hour") or 9), 23))
            s.send_to_hour = max(1, min(int(request.POST.get("send_to_hour") or 19), 24))
            s.repeat_days = max(0, min(int(request.POST.get("repeat_days") or 30), 365))
            s.message = storms.check_message(request.POST.get("message") or s.message)
            s.save()
            messages.success(request, "Storm text settings saved.")
        except (InvalidOperation, ValueError):
            messages.error(request, "One of the numbers did not look right, so nothing was saved.")
        except storms.StormError as exc:
            messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("storms"))
    now = timezone.now()
    rows = []
    for e in StormEvent.objects.filter(expires__gte=now - timedelta(days=storms.READY_DAYS)).order_by("-expires")[:30]:
        ready = storms.is_ready(e, now)
        rows.append({"e": e, "ready": ready, "waiting": e.expires > now, "no_map": not e.geometry,
                     "count": len(storms.audience([e], now, s)["people"]) if ready else None})
    ctx = {**admin.site.each_context(request), "title": "Storm texts", "s": s, "rows": rows, "can_settings": may_storm_settings(request.user),
           "batches": list(StormBatch.objects.all()[:10]), "texting_ready": texting.auto_ready(), "now": now}
    return render(request, "core/storm_texts.html", ctx)


def storm_prepare(request):
    if not may_storms(request.user) or request.method != "POST":
        raise PermissionDenied
    ids = [int(i) for i in request.POST.getlist("event") if i.isdigit()]
    try:
        b = storms.make_batch(ids, request.user)
    except storms.StormError as exc:
        messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("storms"))
    return HttpResponseRedirect(reverse("storm_batch", args=[b.pk]))


def storm_batch_page(request, pk):
    if not may_storms(request.user):
        raise PermissionDenied
    b = get_object_or_404(StormBatch, pk=pk)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "approve":
                storms.approve(b, request.user, request.POST.get("message"))
                messages.success(request, f"Approved. The texts go out between {StormSettings.current().send_from_hour}:00 and {StormSettings.current().send_to_hour}:00, a few hundred an hour.")
            elif action == "save" and b.status == StormBatch.Status.DRAFT:
                b.message = storms.check_message(request.POST.get("message"))
                b.save(update_fields=["message"])
                messages.success(request, "Message saved.")
            elif action == "cancel":
                storms.cancel(b)
                messages.success(request, "Cancelled. Nothing more will be sent from this batch.")
        except storms.StormError as exc:
            messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("storm_batch", args=[b.pk]))
    events = list(b.events.all())
    recips = list(b.recipients.select_related("contact").order_by("id"))
    counts = {k: sum(1 for r in recips if r.status == k) for k in ("pending", "sent", "failed", "skipped")}
    replies = len({r.phone for r in recips if r.status == "sent" and r.text_id and TextMessage.objects.filter(direction="in", phone=r.phone, created_at__gte=r.sent_at).exists()})
    ctx = {**admin.site.each_context(request), "title": "Storm text batch", "b": b, "events": events, "total": len(recips), "counts": counts, "replies": replies,
           "example": storms.render(b.message, recips[0].contact, events) if recips and recips[0].contact else b.message,
           "skipped": sorted(json.loads(b.skipped or "{}").items(), key=lambda kv: -kv[1]), "issues": [r for r in recips if r.status in ("failed", "skipped")][:20],
           "draft": b.status == StormBatch.Status.DRAFT, "open": b.status in (StormBatch.Status.DRAFT, StormBatch.Status.APPROVED)}
    return render(request, "core/storm_batch.html", ctx)
