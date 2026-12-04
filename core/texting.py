"""
Two-way texting with leads and customers (r244). Twilio posts every text that arrives at the company number to /sms/incoming/;
staff reply from the Texts page. No HTML in here, so it can be unit-tested; sending goes through core/sms.py (tests swap `sms._post`).

Rules:
  - every received text is kept, whether or not sending is switched on (Setup > Calling), so nothing a customer says is lost;
  - STOP-type words mark every matching contact and lead "do not text" (Twilio sends the confirmation itself); START-type words
    lift that again, but only where a STOP was recorded;
  - a reply from a lead stops the automatic emails and puts them in today's call queue, and the team is told, as with an email reply;
  - staff may text a number only when it is not opted out AND (the customer texted us in the last 30 days, or their contact
    agreed to texts, or Setup > Reminder texts does not require agreement);
  - a text staff send to a lead counts as first contact and stops the automatic emails; a text on a customer's job lands in the job's
    communications (it feeds the Response times report);
  - an unknown number that floods us (10+ texts in a day) is still kept but no longer creates alerts. Pictures are noted, not stored.
"""
import logging
import re
from datetime import timedelta

from django.db.models import Max
from django.utils import timezone

from . import lead_alerts, sms
from .models import CallSettings, Communication, Contact, Job, Prospect, TextMessage

log = logging.getLogger(__name__)
STOP_WORDS = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit", "revoke", "optout"}
START_WORDS = {"start", "yes", "unstop"}
CONSENT_DAYS = 30
MAX_LENGTH = 1000
FLOOD_PER_DAY = 10


class TextError(Exception):
    """Something staff can read and fix. The message is shown as-is."""


def digits(number):
    return re.sub(r"\D", "", str(number or ""))


def people(number):
    """([contacts], [prospects]) whose phone is this number."""
    n = sms.normalize(number)
    if not n:
        return [], []
    tail = n[-4:]
    contacts = [c for c in Contact.objects.filter(phone__contains=tail).order_by("-id") if sms.normalize(c.phone) == n]
    prospects = [p for p in Prospect.objects.filter(phone__contains=tail).order_by("-id") if sms.normalize(p.phone) == n]
    return contacts, prospects


def _link(number):
    contacts, prospects = people(number)
    contact = contacts[0] if contacts else None
    live = [p for p in prospects if p.status != Prospect.Status.CONVERTED]          # a lead who ticked the text box has both a contact and a lead record
    prospect = live[0] if live else None
    job = Job.objects.filter(primary_contact=contact).order_by("-id").first() if contact else None
    return contact, prospect, job


def opted_out(number):
    contacts, prospects = people(number)
    return any(c.sms_opt_out for c in contacts) or any(p.sms_opt_out for p in prospects)


def ingest(from_number, body, sid="", num_media=0, now=None):
    """Store one received text. Returns the TextMessage, or None for a repeat (same Twilio id) or a number that can't be texted."""
    now = now or timezone.now()
    n = sms.normalize(from_number)
    if not n:
        return None
    if sid and TextMessage.objects.filter(sid=sid, direction="in").exists():
        return None
    text = (body or "").strip()
    pics = int(num_media or 0) if str(num_media or "0").isdigit() else 0
    if pics:
        text = (text + "\n" if text else "") + f"[sent {pics} picture{'s' if pics != 1 else ''}]"
    contact, prospect, job = _link(n)
    flood = not (contact or prospect) and TextMessage.objects.filter(direction="in", phone=n, created_at__gte=now - timedelta(days=1)).count() >= FLOOD_PER_DAY
    rec = TextMessage.objects.create(direction="in", phone=n, body=text[:2000], contact=contact, prospect=prospect, job=job,
                                     sid=sid, status="received", seen=False, created_at=now)
    word = re.sub(r"[^a-z]", "", text.lower())
    contacts, prospects = people(n)
    if word in STOP_WORDS:
        for c in contacts:
            if not c.sms_opt_out:
                c.sms_opt_out = True
                c.save(update_fields=["sms_opt_out"])
        for p in prospects:
            if not p.sms_opt_out:
                p.sms_opt_out = True
                p.save(update_fields=["sms_opt_out"])
        rec.seen = True                      # nothing for staff to answer
        rec.save(update_fields=["seen"])
        return rec
    if word in START_WORDS:
        for c in contacts:
            if c.sms_opt_out:
                c.sms_opt_out = False
                c.save(update_fields=["sms_opt_out"])
        for p in prospects:
            if p.sms_opt_out:
                p.sms_opt_out = False
                p.save(update_fields=["sms_opt_out"])
    from . import text_ask
    if word in text_ask.YES_WORDS and text_ask.took_yes(contacts, n, now):    # r401: a YES to our "agree to texts?" ask
        rec.seen = True
        rec.save(update_fields=["seen"])
    if job and contact:
        Communication.objects.create(job=job, contact=contact, channel="sms", direction="in", body=text[:2000], sent_at=now)
    if prospect is None and contact is not None and not flood:
        from . import storms
        prospect = storms.reply_lead(n, contact, text, now)       # an answer to a storm text becomes a lead (r275)
        if prospect:
            rec.prospect = prospect
            rec.save(update_fields=["prospect"])
    if prospect and not flood:
        fields = ["updated_at"]
        prospect.sequence_stopped = True
        prospect.follow_up_on = timezone.localdate(now)
        fields += ["sequence_stopped", "follow_up_on"]
        prospect.save(update_fields=fields)
        _tell_team(prospect, rec, now)
    if not flood:
        from . import after_hours
        after_hours.text(rec, contact, prospect, now)                    # after hours: tell whoever is on call (never raises)
    return rec


def _tell_team(p, rec, now):
    try:
        from .models import LeadAlertSettings
        s = LeadAlertSettings.current()
        if not s.enabled:
            return
        subject = f"{p.name} texted you"[:200]
        text = f"{p.name} texted: {rec.body[:80]}"
        link = lead_alerts.link().replace("/app/call-queue/", f"/app/texts/{digits(rec.phone)}/") if lead_alerts.link() else ""
        body = f"{p.name} texted the company number.\n\n{rec.body[:800]}\n\n" + (f"Open the conversation: {link}\n" if link else "")
        for e in lead_alerts.recipients(p, s):
            lead_alerts.deliver(e, subject, text, body, s)
    except Exception:                                          # noqa: BLE001  telling the team must never lose the message
        log.exception("Text alert failed")


def agreed(number, now=None):
    """True when we have a real yes: they texted us in the last 30 days, or a matching contact agreed to texts."""
    now = now or timezone.now()
    n = sms.normalize(number)
    if not n:
        return False
    if TextMessage.objects.filter(direction="in", phone=n, created_at__gte=now - timedelta(days=CONSENT_DAYS)).exists():
        return True
    return any(c.sms_consent_at for c in people(n)[0])


def auto_ready():
    return CallSettings.current().texting and sms.configured()


def auto_block(number, now=None):
    """Why an AUTOMATIC text (a follow-up step) must not go to this number ('' if fine). Stricter than staff texts: needs a real yes."""
    n = sms.normalize(number)
    if not n:
        return "no usable phone number"
    if opted_out(n):
        return "asked not to get texts"
    if not agreed(n, now):
        return "has not agreed to texts"
    return ""


def send_auto(number, body, now=None):
    """An automatic follow-up text. Returns the TextMessage. Raises TextError. Does not stop the sequence or count as first contact."""
    now = now or timezone.now()
    n = sms.normalize(number)
    if not auto_ready():
        raise TextError("Texting is not switched on or not set up.")
    held = auto_block(n, now)
    if held:
        raise TextError(held)
    text = (body or "").strip()[:MAX_LENGTH]
    if not text:
        raise TextError("Empty message.")
    if not TextMessage.objects.filter(direction="out", phone=n).exists():
        text += " Reply STOP to opt out."
    contact, prospect, job = _link(n)
    try:
        sid = sms.send(n, text)
    except sms.SmsError as exc:
        if exc.code == sms.OPTED_OUT_CODE:
            for c in people(n)[0]:
                c.sms_opt_out = True
                c.save(update_fields=["sms_opt_out"])
            for p in people(n)[1]:
                p.sms_opt_out = True
                p.save(update_fields=["sms_opt_out"])
        TextMessage.objects.create(direction="out", phone=n, body=text, contact=contact, prospect=prospect, job=job, status="failed", error=str(exc)[:200], created_at=now)
        raise TextError(str(exc)) from None
    return TextMessage.objects.create(direction="out", phone=n, body=text, contact=contact, prospect=prospect, job=job, sid=sid, status="sent", created_at=now)


def consent_block(number, now=None):
    """Why staff may not text this number ('' if fine)."""
    now = now or timezone.now()
    n = sms.normalize(number)
    if not n:
        return "That phone number can't receive texts."
    if opted_out(n):
        return "This person asked not to get texts, so Topside will not send one."
    if TextMessage.objects.filter(direction="in", phone=n, created_at__gte=now - timedelta(days=CONSENT_DAYS)).exists():
        return ""
    contacts, _ = people(n)
    if any(c.sms_consent_at for c in contacts):
        return ""
    from .models import BrandSettings
    brand = BrandSettings.objects.order_by("id").first()
    if brand is None or not getattr(brand, "texts_need_consent", False):
        return ""
    return "This person has not agreed to get texts, and has not texted you in the last 30 days. Ask them to text you first, or record their yes on their contact."


def send(user, number, body, now=None):
    """Staff reply. Returns the stored TextMessage. Raises TextError."""
    now = now or timezone.now()
    if not CallSettings.current().texting:
        raise TextError("Texting from Topside is turned off. An owner can turn it on in Setup > Calling.")
    if not sms.configured():
        raise TextError("Texting is not set up on the server yet (the Twilio keys and number).")
    n = sms.normalize(number)
    text = (body or "").strip()
    if not text:
        raise TextError("Type a message first.")
    if len(text) > MAX_LENGTH:
        raise TextError(f"That message is too long ({len(text)} letters). The limit is {MAX_LENGTH}.")
    held = consent_block(n, now)
    if held:
        raise TextError(held)
    contact, prospect, job = _link(n)
    emp = getattr(user, "employee", None) if user is not None else None
    if emp is None and user is not None:
        from .models import Employee
        emp = Employee.objects.filter(user=user).first()
    try:
        sid = sms.send(n, text)
    except sms.SmsError as exc:
        if exc.code == sms.OPTED_OUT_CODE:
            for c in people(n)[0]:
                c.sms_opt_out = True
                c.save(update_fields=["sms_opt_out"])
            for p in people(n)[1]:
                p.sms_opt_out = True
                p.save(update_fields=["sms_opt_out"])
            raise TextError("This person has replied STOP to your number, so they are marked do-not-text now.") from None
        TextMessage.objects.create(direction="out", phone=n, body=text, contact=contact, prospect=prospect, job=job, employee=emp,
                                   status="failed", error=str(exc)[:200], created_at=now)
        raise TextError(str(exc)) from None
    rec = TextMessage.objects.create(direction="out", phone=n, body=text, contact=contact, prospect=prospect, job=job, employee=emp,
                                     sid=sid, status="sent", created_at=now)
    if job and contact:
        Communication.objects.create(job=job, contact=contact, channel="sms", direction="out", body=text, sent_at=now, by_staff=True)
    if prospect:
        fields = ["updated_at"]
        if not prospect.first_contact_at:
            prospect.first_contact_at = now
            fields.append("first_contact_at")
        if not prospect.sequence_stopped:
            prospect.sequence_stopped = True
            fields.append("sequence_stopped")
        prospect.save(update_fields=fields)
    TextMessage.objects.filter(phone=n, direction="in", seen=False).update(seen=True)
    return rec


def threads(limit=200):
    """[{'phone','name','kind','last','unread','opted_out','pk'}] newest conversation first, unread first."""
    rows = TextMessage.objects.values("phone").annotate(last_at=Max("created_at")).order_by("-last_at")[:limit]
    out = []
    for r in rows:
        ph = r["phone"]
        last = TextMessage.objects.filter(phone=ph).order_by("-created_at", "-id").first()
        unread = TextMessage.objects.filter(phone=ph, direction="in", seen=False).count()
        name, kind, link = label(ph)
        out.append({"phone": ph, "digits": digits(ph), "name": name, "kind": kind, "link": link, "last": last, "unread": unread, "opted_out": opted_out(ph)})
    out.sort(key=lambda t: (t["unread"] == 0,))
    return out


def label(number):
    """(name, 'customer'|'lead'|'', url) for a number."""
    from django.urls import reverse
    contacts, prospects = people(number)
    if contacts:
        c = contacts[0]
        job = Job.objects.filter(primary_contact=c).order_by("-id").first()
        return c.name, "customer", reverse("job_overview", args=[job.pk]) if job else ""
    if prospects:
        p = prospects[0]
        return p.name, "lead", reverse("prospect_timeline", args=[p.pk])
    return sms.normalize(number) or str(number), "", ""


def unseen_count():
    return TextMessage.objects.filter(direction="in", seen=False).values("phone").distinct().count()


def mark_seen(number):
    return TextMessage.objects.filter(phone=sms.normalize(number), direction="in", seen=False).update(seen=True)
