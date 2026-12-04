"""
r401: ask a customer once, by text, to agree to texts.

When a visit is booked from the Add schedule entry form for a customer who hasn't agreed to texts, one text goes out asking them to
reply YES. A YES (or Y) reply from someone who was asked is recorded on their contact as agreeing ("Replied YES to a text"), and from
then on appointment reminders go to them automatically. Each customer is asked at most once. STOP always wins: anyone who replied
STOP, or is marked Do not text, is never asked.

Off unless Setup -> Branding -> "Ask customers to agree to texts" is on, and Twilio is set up. Only the booking form calls this
(never imports, the board, or the schedule tools), so saving data in bulk never sends texts.
"""
import logging

from django.utils import timezone

from . import branding, sms
from .models import Communication, Contact, TextMessage
from .text_consent import confirmation_text, sender_label

log = logging.getLogger(__name__)

YES_WORDS = {"yes", "y"}


def message(entry, brand):
    from .reminders import _clock, _day
    who = sender_label(brand.company_name, getattr(brand, "text_sender_name", ""))
    when = f"{_day(entry.starts_at)} at {_clock(entry.starts_at)}"
    return (f"{who}: Your {entry.get_kind_display().lower()} is booked for {when}. Want a text reminder before visits? "
            "Reply YES to agree. Msg & data rates may apply. Reply STOP to opt out.")


def why_not(entry, brand=None, now=None):
    """Why no ask goes out for this new visit ('' if it should)."""
    from .reminders import LIVE_STATUSES, SKIP_KINDS
    brand = brand or branding.current()
    now = now or timezone.now()
    c = Contact.objects.filter(pk=entry.job.primary_contact_id).first() if entry.job_id else None      # read fresh: a STOP may have just come in
    if not getattr(brand, "ask_text_consent", False):
        return "switched off"
    if not sms.configured():
        return "texting not set up"
    if c is None:
        return "no customer"
    if entry.kind in SKIP_KINDS or entry.status not in LIVE_STATUSES or entry.starts_at <= now:
        return "not a visit we remind about"
    if c.sms_opt_out:
        return "asked not to get texts"
    if c.sms_consent_at:
        return "already agreed"
    if c.sms_ask_sent_at:
        return "already asked"
    if not sms.normalize(c.phone):
        return "no number we can text"
    from . import texting
    if texting.opted_out(sms.normalize(c.phone)):
        return "asked not to get texts"
    return ""


def ask(entry, now=None):
    """Send the one ask for this visit's customer. Returns 'sent', 'failed', or '' when nothing was sent. Never raises."""
    now = now or timezone.now()
    brand = branding.current()
    try:
        if why_not(entry, brand, now):
            return ""
        c = Contact.objects.get(pk=entry.job.primary_contact_id)
        number = sms.normalize(c.phone)
        body = message(entry, brand)
        Contact.objects.filter(pk=c.pk).update(sms_ask_sent_at=now)           # marked first: never asked twice, even if sending fails
        try:
            sid = sms.send(number, body)
        except sms.SmsError as exc:
            if exc.code == sms.OPTED_OUT_CODE:
                Contact.objects.filter(pk=c.pk).update(sms_opt_out=True)
            TextMessage.objects.create(direction="out", phone=number, body=body, contact=c, job=entry.job, status="failed", error=str(exc)[:200], created_at=now)
            return "failed"
        TextMessage.objects.create(direction="out", phone=number, body=body, contact=c, job=entry.job, sid=sid or "", status="sent", created_at=now)
        Communication.objects.create(job=entry.job, contact=c, channel="sms", direction="out", body=body, sent_at=now)
        return "sent"
    except Exception:                                    # a text problem never stops a booking
        log.exception("Text consent ask failed for visit %s", entry.pk)
        return "failed"


def took_yes(contacts, number, now=None):
    """A YES reply. Records agreement for contacts who were asked and haven't agreed; sends one confirmation. Returns the contacts recorded."""
    now = now or timezone.now()
    done = [c for c in contacts if c.sms_ask_sent_at and not c.sms_consent_at and not c.sms_opt_out]
    for c in done:
        c.sms_consent_at, c.sms_consent_how = now, "reply"
        c.save(update_fields=["sms_consent_at", "sms_consent_how", "updated_at"])
    if done and sms.configured():
        brand = branding.current()
        body = confirmation_text(brand.company_name, getattr(brand, "text_sender_name", ""))
        try:
            sid = sms.send(number, body)
            TextMessage.objects.create(direction="out", phone=number, body=body, contact=done[0], sid=sid or "", status="sent", created_at=now)
        except sms.SmsError as exc:
            log.info("Text consent confirmation failed: %s", exc)
    return done
