"""
Phone calls through Topside, recorded, with Twilio doing the phone part (stdlib only; tests swap `_post`, `_request`).

Outbound: the person taps Call. Twilio rings THEIR phone (Employee.phone) first; when they pick up it dials the customer
from the company number and records both sides. Inbound: a customer calls the Twilio number; it rings the company phone
saved in Branding and, if nobody answers, takes a voicemail. Both ways the customer hears the recording notice.

Every call is written to the job (a Communication, which feeds Response times) or to the prospect's notes.
Recordings stay at Twilio and are played through Topside, which writes down who listened. Old ones are deleted on a schedule.

Environment: the same three as texting (TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM, which must be a number, not an MG id).
"""
import base64
import hashlib
import hmac
import logging
import threading
import urllib.error
import urllib.request
from datetime import timedelta
from xml.sax.saxutils import escape

from django.conf import settings
from django.utils import timezone

from . import branding, sms, voice
from .models import CallListen, CallRecord, CallSettings, Communication, Contact, Employee, Job, Prospect

log = logging.getLogger(__name__)
API = "https://api.twilio.com/2010-04-01/Accounts/{sid}"
RING_SECONDS = 25
MAX_VOICEMAIL_SECONDS = 180
MIN_TRANSCRIBE_SECONDS = 10         # shorter recordings are only a greeting or a hang-up
MIN_VOICEMAIL_SECONDS = 3           # a voicemail can be a short "call me back"
MAX_TRANSCRIBE_TRIES = 3


class CallError(Exception):
    pass


# --------------------------------------------------------------------------
# Twilio plumbing
# --------------------------------------------------------------------------
def _sid():
    return sms._env("TWILIO_ACCOUNT_SID")


def _token():
    return sms._env("TWILIO_AUTH_TOKEN")


def number():
    """The Twilio number calls go out from and come in on ('' when not set up or when it is a messaging-service id)."""
    n = sms._env("TWILIO_FROM")
    return "" if n.startswith("MG") else sms.normalize(n)


def configured():
    return bool(_sid() and _token() and number())


def _post(url, fields):
    return sms._post(url, fields, _sid(), _token())


def _request(method, url, headers=None):
    """GET or DELETE with basic auth. Returns (status, headers, body bytes). Tests replace this."""
    req = urllib.request.Request(url, method=method)
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{_sid()}:{_token()}".encode()).decode())
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), b""
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CallError("Could not reach Twilio. Try again in a few minutes.") from exc


def base_url(request=None):
    base = getattr(settings, "PUBLIC_URL", "")
    if not base and request is not None:
        base = request.build_absolute_uri("/").rstrip("/")
    return base


def signature(url, params, token=None):
    data = url + "".join(k + params[k] for k in sorted(params))
    digest = hmac.new((token or _token()).encode(), data.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def valid_signature(request):
    """True when Twilio really sent this request. Without a token set, nothing is valid."""
    if not _token():
        return False
    sent = request.headers.get("X-Twilio-Signature", "")
    params = {k: request.POST.get(k, "") for k in request.POST}
    url = base_url(request) + request.get_full_path()
    return bool(sent) and hmac.compare_digest(sent, signature(url, params))


def webhook_address(request=None):
    return base_url(request) + "/voice/incoming/"


# --------------------------------------------------------------------------
# TwiML
# --------------------------------------------------------------------------
def _xml(*parts):
    return '<?xml version="1.0" encoding="UTF-8"?><Response>' + "".join(parts) + "</Response>"


def _say(text):
    return f'<Say voice="Polly.Joanna">{escape(text)}</Say>'


def whisper_twiml():
    """Played to the customer the moment they pick up (an outbound call), before they are connected."""
    return _xml(_say(CallSettings.current().notice))


def _dial(record, base, target, whisper=False):
    """target is one number or a list of numbers that ring together (the first to answer takes the call)."""
    cb = f"{base}/voice/recorded/{record.pk}/"
    url = f' url="{base}/voice/whisper/"' if whisper else ""
    targets = [target] if isinstance(target, str) else list(target)
    nums = "".join(f"<Number{url}>{escape(t)}</Number>" for t in targets)
    return (f'<Dial callerId="{number()}" timeout="{RING_SECONDS}" answerOnBridge="true" record="record-from-answer-dual" '
            f'recordingStatusCallback="{cb}" recordingStatusCallbackEvent="completed" action="{base}/voice/dialed/{record.pk}/">'
            f"{nums}</Dial>")


def owner_phone(record):
    """The own phone of whoever owns the caller (the lead's assigned person, else the job's estimator), or ''."""
    rep = None
    if record.prospect_id and record.prospect.assigned_to_id:
        rep = record.prospect.assigned_to
    elif record.job_id and record.job.sales_rep_id:
        rep = record.job.sales_rep
    if rep and rep.active:
        return sms.normalize(rep.phone)
    return ""


def connect_twiml(record, base):
    """Twilio has the estimator on the line: tell them who they are calling, then dial the customer."""
    who = (record.prospect.name if record.prospect_id else record.contact.name if record.contact_id else "the customer")
    return _xml(_say(f"Connecting you to {who}. The customer will hear a recording notice."), _dial(record, base, record.customer_number, whisper=True))


def incoming_twiml(record, base):
    office = sms.normalize(branding.current().company_phone)
    targets = [office] if office else []
    if CallSettings.current().ring_owner:
        own = owner_phone(record)
        if own and own not in targets:
            targets.append(own)
    if not targets:
        return voicemail_twiml(record, base)
    return _xml(_say(CallSettings.current().notice), _dial(record, base, targets))


def voicemail_twiml(record, base):
    cb = f"{base}/voice/recorded/{record.pk}/"
    return _xml(_say("Sorry we missed you. Please leave a message after the tone, and we will call you back."),
                f'<Record maxLength="{MAX_VOICEMAIL_SECONDS}" playBeep="true" recordingStatusCallback="{cb}" recordingStatusCallbackEvent="completed"/>',
                _say("Thank you. Goodbye."))


def empty_twiml():
    return _xml()


# --------------------------------------------------------------------------
# Who is on the phone
# --------------------------------------------------------------------------
def find_people(phone):
    """(contact, prospect, job) for a phone number, any of them None."""
    n = sms.normalize(phone)
    if not n:
        return None, None, None
    tail = n[-4:]
    contact = next((c for c in Contact.objects.filter(phone__contains=tail).order_by("-id") if sms.normalize(c.phone) == n), None)
    prospect = None
    if not contact:
        prospect = next((p for p in Prospect.objects.filter(phone__contains=tail).order_by("-id") if sms.normalize(p.phone) == n), None)
    job = Job.objects.filter(primary_contact=contact).order_by("-id").first() if contact else None
    return contact, prospect, job


# --------------------------------------------------------------------------
# Placing a call
# --------------------------------------------------------------------------
def start_outbound(user, base, job=None, prospect=None, now=None):
    s = CallSettings.current()
    if not s.enabled:
        raise CallError("Calling through Topside is turned off. An owner can turn it on in Setup > Calling.")
    if not configured():
        raise CallError("Calling is not set up on the server yet (the Twilio keys and number).")
    emp = getattr(user, "employee", None) if getattr(user, "pk", None) else None
    mine = sms.normalize(getattr(emp, "phone", "")) if emp and emp.active else ""
    if not mine:
        raise CallError("Your employee record needs your own phone number first. Topside rings your phone, then the customer.")
    contact = job.primary_contact if job else None
    target = (contact.phone if contact else prospect.phone) if (job or prospect) else ""
    theirs = sms.normalize(target)
    if not theirs:
        raise CallError("There is no phone number to call on this " + ("job." if job else "prospect."))
    rec = CallRecord.objects.create(direction="out", job=job, prospect=prospect, contact=contact, employee=emp, started_by=user,
                                    customer_number=theirs, staff_number=mine, started_at=now or timezone.now())
    try:
        data = _post(API.format(sid=_sid()) + "/Calls.json", {
            "To": mine, "From": number(), "Url": f"{base}/voice/connect/{rec.pk}/", "Method": "POST",
            "StatusCallback": f"{base}/voice/status/{rec.pk}/", "StatusCallbackEvent": "completed", "Timeout": "30",
        })
    except sms.SmsError as exc:
        rec.status = "failed"
        rec.save(update_fields=["status"])
        finalize(rec)
        raise CallError(str(exc)) from exc
    rec.call_sid = str(data.get("sid", ""))
    rec.save(update_fields=["call_sid"])
    return rec


def start_inbound(from_number, call_sid, now=None):
    contact, prospect, job = find_people(from_number)
    return CallRecord.objects.create(direction="in", job=job, prospect=prospect, contact=contact, call_sid=call_sid or "",
                                     customer_number=sms.normalize(from_number) or str(from_number or "")[:20],
                                     staff_number=sms.normalize(branding.current().company_phone), started_at=now or timezone.now())


# --------------------------------------------------------------------------
# What Twilio tells us afterwards
# --------------------------------------------------------------------------
def dial_done(record, post, base):
    """Twilio's <Dial> action: the customer leg ended. Returns TwiML for what happens next."""
    result = post.get("DialCallStatus", "")
    secs = int(post.get("DialCallDuration", "0") or 0)
    record.duration_seconds = max(record.duration_seconds, secs)
    if result == "completed":
        record.answered = True
        record.status = "answered"
    else:
        record.status = result or "no-answer"
    record.save(update_fields=["duration_seconds", "answered", "status"])
    if record.direction == "in" and not record.answered:
        record.voicemail = True
        record.save(update_fields=["voicemail"])
        return voicemail_twiml(record, base)
    finalize(record)
    return empty_twiml()


def status_done(record, post):
    """The first leg finished. If it never got as far as the customer, say how it ended."""
    final = post.get("CallStatus", "")
    secs = int(post.get("CallDuration", "0") or 0)
    if record.status == "calling":
        record.status = {"completed": "no-answer", "busy": "busy", "no-answer": "no-answer"}.get(final, "failed")
        record.save(update_fields=["status"])
    if not record.duration_seconds:
        record.duration_seconds = 0 if not record.answered else secs
        record.save(update_fields=["duration_seconds"])
    finalize(record)


def recording_done(record, post):
    record.recording_sid = post.get("RecordingSid", "")[:40]
    record.recording_seconds = int(post.get("RecordingDuration", "0") or 0)
    if record.voicemail and record.status in ("calling", "no-answer", "busy", "failed"):
        record.status = "voicemail"
        record.duration_seconds = max(record.duration_seconds, record.recording_seconds)
    record.save(update_fields=["recording_sid", "recording_seconds", "status", "duration_seconds"])
    finalize(record, force=True)
    if CallSettings.current().transcribe and voice.enabled():
        _spawn(record.pk)


def length(seconds):
    m, s = divmod(int(seconds or 0), 60)
    return f"{m} min {s:02d} s" if m else f"{s} s"


def summary(record):
    if record.voicemail:
        return f"Voicemail left, {length(record.recording_seconds)}." if record.recording_sid else "Missed call, no message left."
    if record.answered:
        return f"Call, {length(record.duration_seconds)}" + (", recorded." if record.recording_sid else ".")
    return {"busy": "Called: the line was busy.", "failed": "Call did not go through."}.get(record.status, "Called: no answer.")


def finalize(record, force=False):
    """Write the call to the job and prospect, once. A voicemail waits for its recording (force=True) so the line can say so."""
    record.refresh_from_db()
    if record.logged:
        return
    if record.voicemail and not force and not record.recording_sid:
        return
    text = summary(record)
    if record.voicemail and record.direction == "in":
        from . import after_hours
        after_hours.voicemail(record)                                     # after hours: tell whoever is on call (never raises)
    if record.job_id or record.contact_id:
        Communication.objects.create(job=record.job, contact=record.contact or (record.job.primary_contact if record.job else None),
                                     channel="call", direction=record.direction, body=text, sent_at=record.started_at,
                                     by_staff=record.direction == "out")
    if record.prospect_id and record.direction == "out":
        from . import leads
        outcome = "reached" if record.answered else ("voicemail" if record.status == "voicemail" else "no_answer")
        try:
            leads.log_call(record.prospect, record.started_by, outcome, text="(through Topside) " + text, now=record.started_at)
        except Exception:                                             # noqa: BLE001  a notes problem must not lose the call
            log.exception("Could not log the call to the prospect")
    record.logged = True
    record.save(update_fields=["logged"])


# --------------------------------------------------------------------------
# Recordings
# --------------------------------------------------------------------------
def recording_url(record):
    return API.format(sid=_sid()) + f"/Recordings/{record.recording_sid}.mp3"


def fetch_audio(record, range_header=""):
    """(status, headers, bytes) from Twilio for a recording. Raises CallError when it can't be had."""
    if not record.has_recording:
        raise CallError("There is no recording for this call.")
    headers = {"Range": range_header} if range_header else {}
    status, hdrs, body = _request("GET", recording_url(record), headers)
    if status not in (200, 206):
        raise CallError("Twilio could not provide that recording.")
    return status, hdrs, body


def note_listen(record, user):
    return CallListen.objects.create(call=record, user=user if getattr(user, "pk", None) else None)


# --------------------------------------------------------------------------
# Transcripts and summaries (r243)
# --------------------------------------------------------------------------
def _spawn(pk):
    """Write a call out in the background, so the Twilio callback and the page are not kept waiting. Tests replace this."""
    def run():
        from django.db import connection
        try:
            transcribe_call(CallRecord.objects.get(pk=pk))
        except Exception:                                                    # noqa: BLE001  never let a background job die loudly
            log.exception("Could not write out call %s", pk)
        finally:
            connection.close()
    threading.Thread(target=run, daemon=True).start()


def transcribe_call(record, force=False):
    """Fetch the recording, have it written out, and have it summarised. Returns the status: done, short or failed.
    Raises CallError when asked for something that cannot be done (feature off, nothing recorded)."""
    record.refresh_from_db()
    if not CallSettings.current().transcribe:
        raise CallError("Writing out calls is turned off in Setup > Calling.")
    if not record.has_recording:
        raise CallError("There is no recording for this call.")
    if record.transcript_status in ("done", "short") and not force:
        return record.transcript_status
    if record.recording_seconds < (MIN_VOICEMAIL_SECONDS if record.voicemail else MIN_TRANSCRIBE_SECONDS):
        record.transcript_status = "short"
        record.save(update_fields=["transcript_status"])
        return "short"
    try:
        audio = fetch_audio(record)[2] if voice.configured() else b"demo"
        text = voice.transcribe_call(audio, "call.mp3")
        summary_text = voice.summarize_call(text) if text else ""
    except (voice.VoiceError, CallError) as exc:
        record.transcript_tries += 1
        record.transcript_error = str(exc)[:200]
        retry = getattr(exc, "retry", True)
        record.transcript_status = "" if (retry and record.transcript_tries < MAX_TRANSCRIBE_TRIES) else "failed"
        record.save(update_fields=["transcript_tries", "transcript_error", "transcript_status"])
        return record.transcript_status or "failed"
    record.transcript = text
    record.call_summary = summary_text
    record.transcript_error = ""
    record.transcript_status = "done" if text else "short"
    record.transcribed_at = timezone.now()
    record.save(update_fields=["transcript", "call_summary", "transcript_error", "transcript_status", "transcribed_at"])
    return record.transcript_status


def transcribe_pending(limit=5, now=None):
    """Hourly: write out recent calls the background job missed (a restart, a busy service). Returns how many were done."""
    if not (CallSettings.current().transcribe and voice.enabled()):
        return 0
    since = (now or timezone.now()) - timedelta(days=7)
    qs = (CallRecord.objects.filter(started_at__gte=since, recording_deleted_at__isnull=True, transcript_status="", transcript_tries__lt=MAX_TRANSCRIBE_TRIES)
          .exclude(recording_sid="").order_by("started_at")[:limit])
    n = 0
    for rec in qs:
        if transcribe_call(rec) in ("done", "short"):
            n += 1
    return n


def purge(now=None):
    """Delete recordings older than the retention period, at Twilio and here. Returns how many."""
    s = CallSettings.current()
    if not s.retention_months or not configured():
        return 0
    cutoff = (now or timezone.now()) - timedelta(days=30 * s.retention_months)
    n = 0
    for rec in CallRecord.objects.filter(started_at__lt=cutoff, recording_deleted_at__isnull=True).exclude(recording_sid=""):
        status, _, _ = _request("DELETE", API.format(sid=_sid()) + f"/Recordings/{rec.recording_sid}.json")
        if status in (200, 204, 404):
            rec.recording_deleted_at = now or timezone.now()
            rec.transcript, rec.call_summary = "", ""                       # the words go with the recording
            rec.transcript_status = "gone" if rec.transcript_status == "done" else rec.transcript_status
            rec.save(update_fields=["recording_deleted_at", "transcript", "call_summary", "transcript_status"])
            n += 1
    return n


def sweep(now=None):
    """Hourly: a caller who hung up before leaving a message never triggers a recording callback, so write those calls down here."""
    cutoff = (now or timezone.now()) - timedelta(minutes=15)
    n = 0
    for rec in CallRecord.objects.filter(logged=False, started_at__lt=cutoff):
        if rec.status == "calling":
            rec.status = "failed" if rec.direction == "out" else "no-answer"
            rec.save(update_fields=["status"])
        finalize(rec, force=True)
        n += 1
    return n
