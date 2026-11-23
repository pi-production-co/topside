"""Calling through Topside: Twilio's webhooks, the Call buttons, Setup > Calling, and the Calls page (rules in core/calls.py)."""
import logging
from datetime import timedelta
from urllib.parse import quote

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import calls, claude, voice
from .models import CallRecord, CallSettings, Employee, Job, Prospect

log = logging.getLogger(__name__)


def _twiml(xml):
    return HttpResponse(xml, content_type="text/xml")


def _hook(view):
    """Twilio webhooks: POST only, signed by Twilio, never a 500 that makes Twilio read an error to the caller."""
    @csrf_exempt
    def wrapped(request, *a, **kw):
        if request.method != "POST":
            return HttpResponse(status=405)
        if not calls.valid_signature(request):
            log.warning("Call webhook refused (bad signature): %s", request.path)
            return HttpResponse(status=403)
        try:
            return view(request, *a, **kw)
        except Exception:                                            # noqa: BLE001
            log.exception("Call webhook failed: %s", request.path)
            return _twiml(calls._xml(calls._say("Sorry, something went wrong. Please try again later.")))
    wrapped.__name__ = view.__name__
    return wrapped


@_hook
def incoming(request):
    rec = calls.start_inbound(request.POST.get("From", ""), request.POST.get("CallSid", ""))
    return _twiml(calls.incoming_twiml(rec, calls.base_url(request)))


@_hook
def connect(request, pk):
    rec = get_object_or_404(CallRecord, pk=pk, direction="out")
    return _twiml(calls.connect_twiml(rec, calls.base_url(request)))


@_hook
def whisper(request):
    return _twiml(calls.whisper_twiml())


@_hook
def dialed(request, pk):
    return _twiml(calls.dial_done(get_object_or_404(CallRecord, pk=pk), request.POST, calls.base_url(request)))


@_hook
def status(request, pk):
    calls.status_done(get_object_or_404(CallRecord, pk=pk), request.POST)
    return HttpResponse(status=204)


@_hook
def recorded(request, pk):
    calls.recording_done(get_object_or_404(CallRecord, pk=pk), request.POST)
    return HttpResponse(status=204)


# --------------------------------------------------------------------------
# Call buttons
# --------------------------------------------------------------------------
@require_POST
def start(request):
    """The Call button on a job or a prospect."""
    job = prospect = None
    back = reverse("admin:index")
    if request.POST.get("job"):
        job = get_object_or_404(Job, pk=request.POST["job"])
        if not request.user.has_perm("core.change_job"):
            raise PermissionDenied
        back = reverse("job_overview", args=[job.pk])
    elif request.POST.get("prospect"):
        prospect = get_object_or_404(Prospect, pk=request.POST["prospect"])
        if not request.user.has_perm("core.change_prospect"):
            raise PermissionDenied
        back = reverse("call_queue") + f"?p={prospect.pk}" + (("&list=" + quote(request.POST.get("list", "")[:1000])) if request.POST.get("list") else "") if request.POST.get("next") == "queue" else reverse("admin:core_prospect_change", args=[prospect.pk])
    else:
        raise Http404
    if request.POST.get("auto") and request.POST.get("next") == "queue":
        back += "&auto=1"
    try:
        calls.start_outbound(request.user, calls.base_url(request), job=job, prospect=prospect)
    except calls.CallError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Calling your phone now. Pick up and Topside connects you to the customer.")
    return HttpResponseRedirect(back)


def can_call(request):
    """Whether to show Call buttons at all."""
    return CallSettings.current().enabled and calls.configured() and request.user.has_perm("core.change_job")


# --------------------------------------------------------------------------
# Setup > Calling
# --------------------------------------------------------------------------
def can_manage(request):
    return request.user.has_perm("core.change_callsettings")


@never_cache
def settings_page(request):
    if not request.user.has_perm("core.change_callsettings"):
        raise PermissionDenied
    s = CallSettings.current()
    if request.method == "POST":
        s.enabled = bool(request.POST.get("enabled"))
        s.transcribe = bool(request.POST.get("transcribe"))
        s.texting = bool(request.POST.get("texting"))
        s.ai_assist = bool(request.POST.get("ai_assist"))
        s.ring_owner = bool(request.POST.get("ring_owner"))
        s.notice = (request.POST.get("notice") or "").strip()[:300] or CallSettings._meta.get_field("notice").default
        try:
            s.retention_months = max(0, min(120, int(request.POST.get("retention_months", "12"))))
        except ValueError:
            s.retention_months = 12
        s.save()
        if s.enabled and not calls.configured():
            messages.warning(request, "Saved, but calls will not work yet: the Twilio keys or number are missing on the server.")
        else:
            messages.success(request, "Saved.")
        return HttpResponseRedirect(reverse("call_settings"))
    ctx = {**admin.site.each_context(request), "title": "Calling", "s": s, "ready": calls.configured(), "number": calls.number(),
           "voice_ready": voice.enabled(), "claude_ready": claude.configured(), "webhook": calls.webhook_address(request),
           "sms_webhook": calls.base_url(request) + "/sms/incoming/", "sms_ready": calls.sms.configured(), "company_phone": bool(calls.sms.normalize(calls.branding.current().company_phone))}
    return render(request, "core/call_settings.html", ctx)


# --------------------------------------------------------------------------
# The Calls page and playback
# --------------------------------------------------------------------------
def _can_hear(request):
    return request.user.has_perm("core.view_callrecord")


@never_cache
def calls_page(request):
    if not _can_hear(request):
        raise PermissionDenied
    qs = CallRecord.objects.select_related("job", "prospect", "contact", "employee")
    who = request.GET.get("who", "")
    way = request.GET.get("way", "")
    days = request.GET.get("days", "30")
    if who.isdigit():
        qs = qs.filter(employee_id=int(who))
    if way in ("in", "out"):
        qs = qs.filter(direction=way)
    if days.isdigit() and int(days) > 0:
        qs = qs.filter(started_at__gte=timezone.now() - timedelta(days=int(days)))
    q = request.GET.get("q", "").strip()[:100]
    if q:
        qs = qs.filter(Q(transcript__icontains=q) | Q(call_summary__icontains=q))
    rows = list(qs[:200])
    ctx = {**admin.site.each_context(request), "title": "Calls", "rows": rows, "who": who, "way": way, "days": days, "q": q,
           "transcribing": CallSettings.current().transcribe and voice.enabled(),
           "staff": Employee.objects.filter(calls__isnull=False).distinct().order_by("name"),
           "enabled": CallSettings.current().enabled}
    return render(request, "core/calls.html", ctx)


@require_POST
def transcribe(request, pk):
    """The 'Write it out' button on the Calls page."""
    if not _can_hear(request):
        raise PermissionDenied
    rec = get_object_or_404(CallRecord, pk=pk)
    if not (CallSettings.current().transcribe and voice.enabled()):
        messages.error(request, "Writing out calls is turned off. An owner can turn it on in Setup > Calling.")
    elif not rec.has_recording:
        messages.error(request, "There is no recording for that call.")
    else:
        if rec.transcript_status == "failed":
            rec.transcript_status, rec.transcript_tries = "", 0
            rec.save(update_fields=["transcript_status", "transcript_tries"])
        calls._spawn(rec.pk)
        messages.success(request, "Writing it out now. Refresh this page in a minute.")
    return HttpResponseRedirect(reverse("calls"))


def audio(request, pk):
    if not _can_hear(request):
        raise PermissionDenied
    rec = get_object_or_404(CallRecord, pk=pk)
    try:
        code, hdrs, body = calls.fetch_audio(rec, request.headers.get("Range", ""))
    except calls.CallError:
        raise Http404 from None
    if not request.headers.get("Range") or request.headers.get("Range", "").startswith("bytes=0-"):
        calls.note_listen(rec, request.user)
    resp = HttpResponse(body, status=code, content_type="audio/mpeg")
    for h in ("Content-Range", "Accept-Ranges"):
        if hdrs.get(h):
            resp[h] = hdrs[h]
    resp["Accept-Ranges"] = "bytes"
    resp["Cache-Control"] = "private, no-store"
    return resp
