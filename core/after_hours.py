"""
After-hours alerts to the on-call people (r276).

Outside the work day (before 7 AM, after 6 PM, and all weekend by default) a few things need a person fast: a new web request, a request that says the
roof is leaking right now, a voicemail, a text from a customer or lead. This tells whoever is on call that week (Schedule > On call) the moment it
happens, by text and/or email:
  - normal requests, voicemails and texts go to the on-call estimator; a leaking-now request also goes to the on-call techs;
  - nobody on call that week: it falls back to the New lead alerts watchers, then to the owners, so it is never lost;
  - the same number is alerted again only after a quiet spell (an hour for texts, 15 minutes for the rest);
  - if nobody has texted back, called, or logged anything on the lead after the nudge time (30 minutes), one nudge goes to the same people and the owner.
The on-call week runs Monday to Sunday (a Monday-morning alert counts for the new week). Nothing in here ever raises into the form, the phone line
or the text webhook. Texts to staff go through core/sms.py; email through Django.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from . import branding, lead_alerts, oncall, sms
from .models import AfterHoursAlert, AfterHoursSettings, Employee, LeadAlertSettings, LeadLog, TextMessage

log = logging.getLogger(__name__)
QUIET = {"text": 60, "web": 15, "leak": 15, "voicemail": 15}      # minutes before the same number can alert again
RETRY_HOURS = 3                                                    # an alert nobody could be reached for is retried for this long


def is_after_hours(now, s=None):
    s = s or AfterHoursSettings.current()
    local = timezone.localtime(now)
    if s.weekends_count and local.weekday() >= 5:
        return True
    return not (s.day_start_hour <= local.hour < s.day_end_hour)


def on_call(now):
    return oncall.for_date(timezone.localdate(now))


def owners():
    return list(Employee.objects.filter(role=Employee.Role.OWNER, active=True).order_by("name"))


def recipients(kind, now):
    """(people, note). note says when the usual on-call people were not available."""
    v = on_call(now)
    people = []
    if v:
        if v["estimator"] and v["estimator"].active:
            people.append(v["estimator"])
        if kind == "leak":
            people += [t for t in v["techs"] if t.active]
    people = list(dict.fromkeys(people))
    if people:
        return people, ""
    fallback = list(LeadAlertSettings.current().watchers.filter(active=True)) or owners()
    return fallback, "Nobody is set as on call this week, so this went to the usual alert people."


def _url(name, *args):
    base = getattr(settings, "PUBLIC_URL", "")
    return f"{base}{reverse(name, args=args)}" if base else ""


def _message(kind, summary, url, nudge=False, mins=0):
    head = {"leak": "LEAKING NOW, after hours", "web": "After-hours request", "voicemail": "After-hours voicemail", "text": "After-hours text"}[kind]
    if nudge:
        head = f"STILL NO ANSWER ({mins} min): {head}"
    text = f"{head}: {summary}" + (f" {url}" if url else "")
    body = f"{head}\n\n{summary}\n" + (f"\nOpen it: {url}\n" if url else "") + f"\n{branding.site_title()}"
    return head[:200], text[:300], body


def _send(people, subject, text, body, s):
    sent = 0
    for e in people:
        sent += lead_alerts.deliver(e, subject, text, body, s)
    return sent


def trigger(kind, summary, url="", prospect=None, contact=None, phone="", now=None):
    """Alert the on-call people now, if it is after hours and this kind is on. Returns the AfterHoursAlert or None. Never raises."""
    now = now or timezone.now()
    try:
        s = AfterHoursSettings.current()
        if not s.enabled or not getattr(s, {"web": "on_web", "leak": "on_leak", "voicemail": "on_voicemail", "text": "on_text"}[kind]) or not is_after_hours(now, s):
            return None
        n = sms.normalize(phone) or ""
        if n and AfterHoursAlert.objects.filter(phone=n, kind=kind, created_at__gte=now - timedelta(minutes=QUIET[kind])).exists():
            return None
        people, note = recipients(kind, now)
        alert = AfterHoursAlert.objects.create(kind=kind, summary=(summary + (" " + note if note else ""))[:300], prospect=prospect, contact=contact, phone=n,
                                               sent_to=", ".join(p.name for p in people)[:300], created_at=now)
        subject, text, body = _message(kind, summary, url)
        if _send(people, subject, text, body, s):
            AfterHoursAlert.objects.filter(pk=alert.pk).update(alerted_at=now)
            alert.alerted_at = now
        return alert
    except Exception:                                              # noqa: BLE001  an alert problem must never break a form, a call or a text
        log.exception("After-hours alert failed")
        return None


# ---------------------------------------------------------------- the four triggers
def _leaking(prospect):
    return any("leak" in a.label.lower() and a.answer.strip().lower() in ("yes", "y", "true") for a in prospect.intake_answers.all())


def web_request(prospect, repeat=False, now=None):
    where = ", ".join(x for x in (prospect.city, prospect.state) if x)
    bits = [prospect.name] + [x for x in (prospect.phone, where) if x]
    leak = _leaking(prospect)
    summary = " | ".join(bits) + (" | Says the roof is leaking now" if leak else "") + (" (asked again)" if repeat else "")
    return trigger("leak" if leak else "web", summary, _url("admin:core_prospect_change", prospect.pk), prospect=prospect, phone=prospect.phone, now=now)


def voicemail(record, now=None):
    if record.direction != "in":
        return None
    who = (record.contact.name if record.contact_id else record.prospect.name if record.prospect_id else "") or record.customer_number or "an unknown number"
    return trigger("voicemail", f"{who} left a voicemail ({record.recording_seconds or 0}s). Listen on the Calls page.", _url("calls"),
                   prospect=record.prospect, contact=record.contact, phone=record.customer_number, now=now)


def text(rec, contact=None, prospect=None, now=None):
    who = (contact.name if contact else prospect.name if prospect else "") or rec.phone
    return trigger("text", f"{who} texted: {rec.body[:100]}", _url("text_thread", "".join(ch for ch in rec.phone if ch.isdigit())),
                   prospect=prospect, contact=contact, phone=rec.phone, now=now)


# ---------------------------------------------------------------- follow-through
def responded(alert):
    """Has anyone texted back, called, or logged something since the alert?"""
    since = alert.alerted_at or alert.created_at
    if alert.phone:
        if TextMessage.objects.filter(phone=alert.phone, direction="out", created_at__gt=since).exists():
            return True
        from .models import CallRecord
        if CallRecord.objects.filter(customer_number=alert.phone, direction="out", started_at__gt=since).exists():
            return True
    p = alert.prospect
    if p is not None:
        if LeadLog.objects.filter(prospect=p, at__gt=since).exists() or (p.first_contact_at and p.first_contact_at > since):
            return True
    return False


def run_auto(now=None):
    """The hourly job: retry alerts nobody could be reached for, then send one nudge for alerts nobody answered. Returns {'retried','nudges','note'}."""
    now = now or timezone.now()
    out = {"retried": 0, "nudges": 0, "note": ""}
    s = AfterHoursSettings.current()
    if not s.enabled:
        out["note"] = "After-hours alerts are off."
        return out
    for a in AfterHoursAlert.objects.filter(alerted_at__isnull=True, created_at__gte=now - timedelta(hours=RETRY_HOURS)):
        people, _ = recipients(a.kind, a.created_at)
        subject, text_, body = _message(a.kind, a.summary, "")
        if _send(people, subject, text_, body, s):
            AfterHoursAlert.objects.filter(pk=a.pk).update(alerted_at=now)
            out["retried"] += 1
    if s.nudge_minutes:
        due = now - timedelta(minutes=s.nudge_minutes)
        for a in AfterHoursAlert.objects.filter(alerted_at__isnull=False, alerted_at__lte=due, nudged_at__isnull=True, created_at__gte=now - timedelta(hours=12)).select_related("prospect"):
            AfterHoursAlert.objects.filter(pk=a.pk).update(nudged_at=now)          # tried once; a nudge that cannot be delivered is not repeated
            if responded(a):
                continue
            people, _ = recipients(a.kind, a.created_at)
            if s.nudge_owner:
                people = list(dict.fromkeys(people + owners()))
            mins = int((now - a.alerted_at).total_seconds() // 60)
            subject, text_, body = _message(a.kind, a.summary, "", nudge=True, mins=mins)
            if _send(people, subject, text_, body, s):
                out["nudges"] += 1
    return out
