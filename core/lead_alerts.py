"""
New-lead alerts: tell the right person the moment a web inquiry arrives, and nudge them if nobody has called.

Rules:
  - off until switched on; only inquiries that arrive after that moment are alerted (nothing about the existing list);
  - only web inquiries (the Request an estimate form) trigger an alert. Imported lists and people staff add by hand do not;
  - the alert goes to whoever the lead is assigned to, plus the "watchers" chosen in Setup > New lead alerts, by text and/or email;
  - texts and emails go out 7 AM to 9 PM company time. An inquiry that comes in at night is alerted at the first run after 7 AM;
  - the nudge goes out once, if nobody has logged a call or spoken to the lead within the chosen number of minutes;
  - the hourly job picks up anything the instant alert missed (a failure, night time). Nothing here ever raises into the form.
Pure Python plus the ORM (no HTML) so it can be unit-tested; texts go through core/sms.py, mail through Django.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse
from django.utils import timezone

from . import branding, estimates, sms
from .models import LeadAlertSettings, Prospect

log = logging.getLogger(__name__)
AWAKE_FROM, AWAKE_TO = 7, 21
GIVE_UP_HOURS = 24            # an alert that still cannot be delivered after this long is dropped, so it does not retry forever


def _awake(now):
    return AWAKE_FROM <= timezone.localtime(now).hour < AWAKE_TO


def _email_for(emp):
    return (emp.email or (emp.user.email if emp.user_id else "") or "").strip()


def recipients(p, s=None):
    s = s or LeadAlertSettings.current()
    out = {}
    if p.assigned_to_id and p.assigned_to.active:
        out[p.assigned_to_id] = p.assigned_to
    for e in s.watchers.filter(active=True):
        out.setdefault(e.pk, e)
    return list(out.values())


def link():
    base = getattr(settings, "PUBLIC_URL", "")
    return f"{base}{reverse('call_queue')}" if base else ""


def message(p, nudge=False, now=None):
    """(subject, short text for a text message, longer email body)."""
    want = dict(Prospect._meta.get_field("interest").choices).get(p.interest, "")
    where = ", ".join(x for x in (p.city, p.state) if x)
    bits = [p.name] + [x for x in (p.phone, where) if x]
    detail = " | ".join(bits) + (f" | Wants: {want}" if want and p.interest else "")
    mins = int(((now or timezone.now()) - p.created_at).total_seconds() // 60)
    head = f"Still no call: {mins} min since this lead came in." if nudge else "New lead!"
    url = link()
    text = f"{head} {detail}" + (f" {url}" if url else "")
    subject = (f"No one has called {p.name} yet" if nudge else f"New lead: {p.name}")[:200]
    body = f"{head}\n\n{detail}\n" + (f"\n{p.notes.strip()[:500]}\n" if p.notes.strip() else "") + (f"\nCall them from the queue: {url}\n" if url else "") + f"\n{branding.site_title()}"
    return subject, text[:300], body


def deliver(emp, subject, text, body, s):
    """Text and/or email one person. Returns how many went out."""
    sent = 0
    if s.by_text and emp.phone and sms.configured() and sms.normalize(emp.phone):
        try:
            sms.send(emp.phone, text)
            sent += 1
        except sms.SmsError as exc:
            log.warning("Lead alert text to %s failed: %s", emp.name, exc)
    to = _email_for(emp)
    if s.by_email and to and estimates.email_ready():
        try:
            send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [to], fail_silently=False)
            sent += 1
        except Exception as exc:                                    # noqa: BLE001  a mail problem must never break the form or the job
            log.warning("Lead alert email to %s failed: %s", emp.name, estimates.mail_error_detail(exc))
    return sent


def _alert(p, s, now, nudge=False):
    subject, text, body = message(p, nudge, now)
    return sum(deliver(e, subject, text, body, s) for e in recipients(p, s))


def mark(p, now=None):
    """Called when a web inquiry arrives (new or repeat): queue an alert, and send it straight away if it can go now."""
    now = now or timezone.now()
    s = LeadAlertSettings.current()
    if not s.enabled or not s.enabled_on:
        return False
    Prospect.objects.filter(pk=p.pk).update(alert_pending=True, alerted_at=None, nudged_at=None)
    p.refresh_from_db()
    try:
        return send_pending(p, s, now)
    except Exception:                                              # noqa: BLE001  the form must always succeed; the hourly job retries
        log.exception("New lead alert failed")
        return False


def send_pending(p, s, now):
    if not _awake(now):
        return False
    if _alert(p, s, now):
        Prospect.objects.filter(pk=p.pk).update(alert_pending=False, alerted_at=now)
        return True
    return False


def run_auto(now=None):
    """The hourly job. Returns {'alerts','nudges','note'}."""
    now = now or timezone.now()
    out = {"alerts": 0, "nudges": 0, "note": ""}
    s = LeadAlertSettings.current()
    if not s.enabled or not s.enabled_on:
        out["note"] = "New lead alerts are off."
        return out
    if not _awake(now):
        out["note"] = "Outside alert hours."
        return out
    for p in Prospect.objects.filter(alert_pending=True, created_at__gte=s.enabled_on).select_related("assigned_to"):
        if send_pending(p, s, now):
            out["alerts"] += 1
        elif now - p.created_at > timedelta(hours=GIVE_UP_HOURS):
            Prospect.objects.filter(pk=p.pk).update(alert_pending=False)
    if s.nudge_minutes:
        due = now - timedelta(minutes=s.nudge_minutes)
        for p in Prospect.objects.filter(alerted_at__isnull=False, alerted_at__lte=due, nudged_at__isnull=True, first_contact_at__isnull=True,
                                         status=Prospect.Status.NEW).select_related("assigned_to"):
            _alert(p, s, now, nudge=True)                          # tried once; a nudge that cannot be delivered is not repeated
            Prospect.objects.filter(pk=p.pk).update(nudged_at=now)
            out["nudges"] += 1
    return out


def waiting(now=None):
    """Alerted web leads nobody has spoken to yet after 10 minutes, for the dashboard: (count, names)."""
    now = now or timezone.now()
    rows = Prospect.objects.filter(alerted_at__isnull=False, first_contact_at__isnull=True, status=Prospect.Status.NEW,
                                   created_at__lte=now - timedelta(minutes=10)).order_by("created_at")
    names = list(rows.values_list("name", flat=True))
    return len(names), names
