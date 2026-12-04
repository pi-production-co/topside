"""
Appointment reminder texts: "your tear-off is tomorrow around 8 AM".

Two ways to send, same rules:
  * automatically: `python manage.py send_reminders` (run it hourly from a Render cron job), which texts
    tomorrow's visits once it is past the "send from" hour set in Setup -> Branding
  * by hand: the Reminders page lists the next two days and has a Send button per visit

Rules, checked every time:
  * only planned / confirmed visits that have not started yet; material deliveries are skipped (nobody needs to be home)
  * the customer is the job's main contact; no usable number, or "Do not text" ticked, means no text
  * the automatic run only texts customers whose preferred contact is Text; the Send button can override that
  * one text per visit per start time. A visit moved to a new time is reminded again
  * a failed send is tried again by the next automatic run, up to 3 tries
  * if the customer has replied STOP, Twilio refuses; we tick "Do not text" on them so it never happens again

Pure Python plus the ORM (no HTML) so it can be unit-tested; texts go out through core/sms.py.
"""
import re
import string
from datetime import datetime, time, timedelta

from django.db import transaction
from django.utils import timezone

from . import branding, sms, text_consent
from .models import REMINDER_DEFAULT, Communication, ReminderSent, ScheduleEntry

MAX_TRIES = 3
SKIP_KINDS = (ScheduleEntry.Kind.DELIVERY,)
LIVE_STATUSES = (ScheduleEntry.Status.PLANNED, ScheduleEntry.Status.CONFIRMED)


def _clock(dt):
    return timezone.localtime(dt).strftime("%I:%M %p").lstrip("0")        # no %-I: Windows


def _day(dt):
    d = timezone.localtime(dt)
    return f"{d:%A}, {d:%b} {d.day}"


def address_of(entry):
    site = entry.job.site
    return ", ".join(p for p in (site.address, site.city) if p)


def render_message(entry, brand=None):
    """The text for this visit, from the saved template (falls back to the standard one if it is broken)."""
    brand = brand or branding.current()
    first = entry.job.primary_contact.greeting_name
    values = {
        "first_name": first,
        "company": brand.company_name,
        "kind": entry.get_kind_display().lower(),
        "day": _day(entry.starts_at),
        "time": _clock(entry.starts_at),
        "address": address_of(entry),
    }
    try:
        text = string.Formatter().vformat(brand.reminder_message or REMINDER_DEFAULT, (), values).strip()
    except (ValueError, IndexError, KeyError):
        text = REMINDER_DEFAULT.format(**values)
    return re.sub(r"(?<!\.)\.\.(?!\.)", ".", text)         # "Summit Roofing Co." + "." must not read "Co."


def _window(now, days):
    """(start, end): from now to the end of the local day `days` days ahead."""
    local = timezone.localtime(now)
    last = datetime.combine(local.date() + timedelta(days=days), time.max)
    return now, timezone.make_aware(last, timezone.get_current_timezone())


def _row(entry, brand):
    contact = entry.job.primary_contact
    number = sms.normalize(contact.phone)
    sent = ReminderSent.objects.filter(schedule_entry=entry, starts_at=entry.starts_at)
    tries = sent.filter(status="failed").count()
    row = {
        "entry": entry, "contact": contact, "number": number, "tries": tries,
        "message": render_message(entry, brand), "state": "ready", "why": "", "auto": True,
    }
    done = sent.filter(status="sent").order_by("-created_at").first()
    if done:
        row.update(state="sent", why=f"Sent {timezone.localtime(done.created_at):%a %I:%M %p}".replace(" 0", " "), sent_at=done.created_at)
    elif contact.sms_opt_out:
        row.update(state="skip", why="Customer asked not to get texts")
    elif not number:
        row.update(state="skip", why="No usable phone number")
    elif text_consent.consent_block(contact, brand):
        row.update(state="skip", why="Has not agreed to get texts yet")
    elif contact.preferred_contact != contact.Channel.SMS and not contact.sms_consent_at:      # r396: agreeing to texts is enough, whatever way they like to be reached
        row.update(auto=False, why=f"Prefers a {contact.get_preferred_contact_display().lower()}, so it is not sent automatically")
    if row["state"] == "ready" and tries >= MAX_TRIES:
        row.update(auto=False, why="Failed 3 times; check the number, then press Send")
    return row


def plan(now=None, days=1):
    """Visits from now through the end of `days` days ahead, each with what would happen to it."""
    now = now or timezone.now()
    brand = branding.current()
    start, end = _window(now, days)
    qs = (
        ScheduleEntry.objects.filter(starts_at__gte=start, starts_at__lte=end, status__in=LIVE_STATUSES)
        .exclude(kind__in=SKIP_KINDS)
        .select_related("job__primary_contact", "job__site", "assigned_crew")
        .order_by("starts_at")
    )
    return [_row(e, brand) for e in qs]


def send_one(entry_id, *, manual=False, now=None):
    """Text one visit's customer. Returns the ReminderSent row. Raises sms.SmsError for problems a person should read."""
    now = now or timezone.now()
    brand = branding.current()
    with transaction.atomic():
        entry = ScheduleEntry.objects.select_for_update(of=("self",)).select_related("job__primary_contact", "job__site").get(pk=entry_id)
        contact = entry.job.primary_contact
        if entry.status not in LIVE_STATUSES or entry.starts_at <= now:
            raise sms.SmsError("That visit is not coming up any more.")
        if contact.sms_opt_out:
            raise sms.SmsError(f"{contact.name} asked not to get texts.")
        held = text_consent.consent_block(contact, brand)
        if held:
            raise sms.SmsError(held)
        if ReminderSent.objects.filter(schedule_entry=entry, starts_at=entry.starts_at, status="sent").exists():
            raise sms.SmsError("A reminder for this visit was already sent.")
        number = sms.normalize(contact.phone)
        body = render_message(entry, brand)
        base = dict(schedule_entry=entry, starts_at=entry.starts_at, contact=contact, to_number=number, body=body, manual=manual)
        failure = None
        try:
            provider_id = sms.send(contact.phone, body)
        except sms.SmsError as exc:
            failure = exc
        else:
            row = ReminderSent.objects.create(status="sent", provider_id=provider_id[:60], **base)
            Communication.objects.create(job=entry.job, contact=contact, channel="sms", direction="out", body=body, sent_at=now)
    if failure:                                   # recorded after the lock is released, so it is kept
        if failure.code == sms.OPTED_OUT_CODE:
            contact.sms_opt_out = True
            contact.save(update_fields=["sms_opt_out", "updated_at"])
        ReminderSent.objects.create(status="failed", error=str(failure)[:300], **base)
        raise failure
    return row


def run_auto(now=None):
    """What the hourly job does. Returns {'sent': n, 'failed': n, 'skipped': n, 'note': text}."""
    now = now or timezone.now()
    brand = branding.current()
    out = {"sent": 0, "failed": 0, "skipped": 0, "note": ""}
    if not brand.reminders_on:
        out["note"] = "Reminder texts are turned off (Setup -> Branding)."
        return out
    if not sms.configured():
        out["note"] = "Texting is not set up (TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM)."
        return out
    local = timezone.localtime(now)
    if local.hour < brand.reminder_send_hour:
        out["note"] = f"Too early: reminders go out from {brand.reminder_send_hour}:00."
        return out
    tomorrow = local.date() + timedelta(days=1)
    for row in plan(now, days=1):
        entry = row["entry"]
        if timezone.localtime(entry.starts_at).date() != tomorrow or row["state"] != "ready" or not row["auto"]:
            out["skipped"] += 1
            continue
        try:
            send_one(entry.pk, now=now)
            out["sent"] += 1
        except sms.SmsError:
            out["failed"] += 1
    return out
