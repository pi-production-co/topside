"""On-my-way texts (r198): a crew member taps a button on the field page and today's customer gets
"Hi Sarah, this is Dale from P.I. Roofing. We're on our way to 123 Main St and should be there in about 20 minutes."

Rules, checked every time:
  * the visit is on the signed-in crew member's own schedule (myday.is_mine), is today, and is still live (planned / confirmed / in progress)
  * the customer is the job's main contact: needs a usable number, no "Do not text", and consent when Branding requires it (same rules as reminders)
  * one on-my-way text per visit per day (the second tap says when the first went out), so a double tap cannot text twice
  * if the customer has replied STOP, Twilio refuses; we tick "Do not text" so it never happens again
  * every text is saved in the customer's and job's communications
Pure Python plus the ORM (no HTML) so it can be unit-tested; texts go out through core/sms.py."""
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import branding, myday, reminders, sms, text_consent
from .models import Communication, OnMyWaySent, ScheduleEntry

MINUTES = (10, 20, 30, 45)                  # what the buttons offer; 0 means "just heading there"
LIVE = (ScheduleEntry.Status.PLANNED, ScheduleEntry.Status.CONFIRMED, ScheduleEntry.Status.IN_PROGRESS)
SKIP_KINDS = reminders.SKIP_KINDS           # material deliveries: nobody is waiting for the crew


class OnMyWayError(Exception):
    """Something a crew member can read as-is."""


def _why_not(entry, brand, today):
    """'' when this visit's customer can be texted right now, else the reason."""
    if entry.kind in SKIP_KINDS:
        return "No text for deliveries."
    if timezone.localtime(entry.starts_at).date() != today and not (timezone.localtime(entry.starts_at).date() <= today <= timezone.localtime(entry.ends_at).date()):
        return "This visit is not today."
    if entry.status not in LIVE:
        return "This visit is not active any more."
    contact = entry.job.primary_contact
    if contact.sms_opt_out:
        return f"{contact.name} asked not to get texts. Call instead."
    held = text_consent.consent_block(contact, brand)
    if held:
        return f"{contact.name} has not agreed to texts yet. Call instead."
    if not sms.normalize(contact.phone):
        return "No usable phone number for this customer. Call instead."
    if not sms.configured():
        return "Texting is not set up yet. Ask the office."
    return ""


def status(entry, now=None):
    """What the button should show: {'ok': can send, 'why': reason if not, 'sent_at': when it already went out today or None}."""
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    sent = OnMyWaySent.objects.filter(schedule_entry=entry, day=today).first()
    if sent:
        return {"ok": False, "why": "", "sent_at": sent.created_at}
    why = _why_not(entry, branding.current(), today)
    return {"ok": not why, "why": why, "sent_at": None}


def message(entry, emp, minutes, brand=None):
    brand = brand or branding.current()
    first = entry.job.primary_contact.greeting_name
    who = (emp.name or "").split(" ")[0] or "your crew"
    where = reminders.address_of(entry)
    eta = f" and should be there in about {minutes} minutes" if minutes else ""
    return f"Hi {first}, this is {who} from {brand.company_name}. We're on our way to {where}{eta}. Reply STOP to opt out."


def send(emp, visit_id, minutes, now=None):
    """Text the customer. Returns the OnMyWaySent row. Raises OnMyWayError with a message the crew member can read."""
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    if isinstance(minutes, bool) or minutes not in (0,) + MINUTES:
        raise OnMyWayError("Pick how long until you arrive.")
    brand = branding.current()
    failure = None
    with transaction.atomic():
        entry = (ScheduleEntry.objects.select_for_update(of=("self",)).select_related("job__primary_contact", "job__site", "assigned_crew")
                 .filter(pk=visit_id if isinstance(visit_id, int) and not isinstance(visit_id, bool) else 0).first())
        if not entry or not myday.is_mine(emp, entry):
            raise OnMyWayError("That visit is not on your schedule. Refresh the page.")
        done = OnMyWaySent.objects.filter(schedule_entry=entry, day=today).first()
        if done:
            raise OnMyWayError(f"Already texted at {timezone.localtime(done.created_at).strftime('%I:%M %p').lstrip('0')}.")
        why = _why_not(entry, brand, today)
        if why:
            raise OnMyWayError(why)
        contact = entry.job.primary_contact
        body = message(entry, emp, minutes, brand)
        try:
            sms.send(contact.phone, body)
        except sms.SmsError as exc:
            failure = exc
        else:
            try:
                row = OnMyWaySent.objects.create(schedule_entry=entry, day=today, employee=emp, minutes=minutes, body=body, to_number=sms.normalize(contact.phone))
            except IntegrityError:                  # two taps at once: the other one won
                raise OnMyWayError("Already texted.")
            Communication.objects.create(job=entry.job, contact=contact, channel="sms", direction="out", body=body, sent_at=now)
    if failure:
        if failure.code == sms.OPTED_OUT_CODE:
            contact.sms_opt_out = True
            contact.save(update_fields=["sms_opt_out", "updated_at"])
            raise OnMyWayError(f"{contact.name} asked not to get texts. Call instead.")
        raise OnMyWayError(str(failure))
    return row
