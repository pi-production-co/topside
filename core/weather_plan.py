"""
Weather-aware scheduling: which visits are at risk this week, a suggested dry day for each,
moving a visit there, and the text that tells the customer.

Everything here is a suggestion until someone presses a button. Moving a visit rains out that
day's slice (so the history stays) and puts a new planned visit on the chosen day, using the same
rules as the schedule board. The customer text follows the same consent rules as every other text.
"""
import string
from datetime import timedelta

from django.utils import timezone

from . import branding, moves, reminders, sms, text_consent, weather
from .models import Communication, ScheduleEntry

LOOKAHEAD = 14          # how far to search for a dry day


class WeatherPlanError(Exception):
    """A problem a person should read."""


def is_workday(d):
    return d.weekday() < 5


def next_dry_day(after, forecast=None):
    """First Mon-Fri after `after` that the forecast does not flag. Days past the forecast are assumed fine."""
    forecast = weather.forecast() if forecast is None else forecast
    for i in range(1, LOOKAHEAD + 1):
        d = after + timedelta(days=i)
        if is_workday(d) and not forecast.get(d, {}).get("risky"):
            return d
    return after + timedelta(days=1)


def _contact_state(entry, brand):
    c = entry.job.primary_contact
    if c.sms_opt_out:
        return False, "Customer asked not to get texts"
    if not sms.normalize(c.phone):
        return False, "No usable phone number"
    held = text_consent.consent_block(c, brand)
    if held:
        return False, "Has not agreed to get texts yet"
    return True, ""


def at_risk(today=None):
    """[{date, label, text, rain_pct, suggest, visits:[{entry, contact, can_text, why, message}]}] for risky days in the next week."""
    today = today or timezone.localdate()
    fc = weather.forecast()
    brand = branding.current()
    out = []
    for day, w in sorted(weather.risky_days().items()):
        if day < today or day > today + timedelta(days=7):
            continue
        entries = moves.rainable_on(day)
        if not entries:
            continue
        suggest = next_dry_day(day, fc)
        rows = []
        for e in entries:
            ok, why = _contact_state(e, brand)
            rows.append({"entry": e, "contact": e.job.primary_contact, "can_text": ok, "why": why,
                         "heads_up": heads_up_message(e, day, brand), "moved": moved_message(e, day, suggest, brand),
                         "multi": timezone.localtime(e.starts_at).date() != timezone.localtime(e.ends_at - timedelta(seconds=1)).date()})
        out.append({"date": day, "iso": day.isoformat(), "label": f"{day:%A} {day.month}/{day.day}", "text": w["text"], "rain_pct": w["rain_pct"],
                    "suggest": suggest, "suggest_iso": suggest.isoformat(), "suggest_label": f"{suggest:%a} {suggest.month}/{suggest.day}", "rows": rows})
    return out


def _fmt(template, entry, brand, **extra):
    first = (entry.job.primary_contact.name or "").split(" ")[0] or "there"
    values = {"first_name": first, "company": brand.company_name or "our office", "kind": entry.get_kind_display().lower(),
              "address": reminders.address_of(entry), **extra}
    return " ".join(string.Formatter().vformat(template, (), values).split())


def _short(d):
    return f"{d:%A}, {d:%b} {d.day}"


def heads_up_message(entry, day, brand=None):
    brand = brand or branding.current()
    return _fmt("Hi {first_name}, this is {company}. Rain is in the forecast for {day}, so your {kind} at {address} may need to move. "
                "We'll text you to confirm either way. Reply STOP to opt out.", entry, brand, day=_short(day))


def moved_message(entry, old_day, new_day, brand=None):
    brand = brand or branding.current()
    return _fmt("Hi {first_name}, this is {company}. Because of the weather, we've moved your {kind} at {address} from {old} to {new} "
                "around {time}. Call us if that doesn't work. Reply STOP to opt out.", entry, brand,
                old=_short(old_day), new=_short(new_day), time=reminders._clock(entry.starts_at))


def send_text(entry, body, *, now=None):
    """Text the job's customer. Raises WeatherPlanError for anything a person should read; logs a Communication."""
    if not sms.configured():
        raise WeatherPlanError("Texting is not set up yet, so the customer was not texted.")
    contact = entry.job.primary_contact
    if contact.sms_opt_out:
        raise WeatherPlanError(f"{contact.name} asked not to get texts.")
    held = text_consent.consent_block(contact, branding.current())
    if held:
        raise WeatherPlanError(held)
    number = sms.normalize(contact.phone)
    if not number:
        raise WeatherPlanError("That customer has no usable phone number.")
    body = (body or "").strip()[:700]
    if not body:
        raise WeatherPlanError("The text is empty.")
    try:
        sms.send(contact.phone, body)
    except sms.SmsError as exc:
        if exc.code == sms.OPTED_OUT_CODE:
            contact.sms_opt_out = True
            contact.save(update_fields=["sms_opt_out", "updated_at"])
        raise WeatherPlanError(str(exc)) from exc
    Communication.objects.create(job=entry.job, contact=contact, channel="sms", direction="out", body=body, sent_at=now or timezone.now())
    return number


def move_to(entry_id, day, new_day):
    """Rain out `day` for this visit, then reschedule that slice onto `new_day`. Returns (new_entry, result, warnings)."""
    if new_day <= day or not is_workday(new_day):
        raise WeatherPlanError("Pick a weekday after the rainy day.")
    entries = moves.rainable_on(day, [entry_id])
    if not entries:
        raise WeatherPlanError("That visit is not on the schedule for that day any more. Refresh the page.")
    result = moves.rain_out(day, [entry_id])
    rained = [e for e in result["changed"] + result["created"] if e.status == ScheduleEntry.Status.RAINED_OUT and not e.rescheduled_to.exists()]
    if not rained:
        raise WeatherPlanError("Could not find the rained-out day to reschedule.")
    slice_ = rained[0]
    delta = (new_day - timezone.localtime(slice_.starts_at).date()).days
    moved = moves.apply_move(slice_, delta_days=delta)
    return moved["entry"], result, moved.get("warnings", [])
