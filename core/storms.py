"""
Storm texts to past customers who agreed to texts (r275).

How it works:
  1. Every hour (send_reminders) the National Weather Service's free alert feed is read for the chosen state. Tornado warnings, and severe
     thunderstorm warnings with big enough hail or wind, are kept as storm events. Nothing is sent yet.
  2. Once a warning has expired the storm has passed and the event is "ready". On the Storm texts page a person ticks one or more ready events and
     Topside builds a batch: customers who AGREED to texts (and never replied STOP) with a mapped property inside the warned area, minus anyone
     storm-texted in the last 30 days, capped at the batch limit.
  3. An owner or office person reads the message and the numbers and presses Approve. Only then does anything go out.
  4. The hourly job sends approved batches, only between the chosen hours (9 AM to 7 PM by default), at most SEND_PER_RUN a run. Each text is
     checked again just before it goes (opt-out, consent), and "Reply STOP" is always in the message.
  5. A customer who replies becomes a lead in the call queue (source "Storm text") and the team is told, as with any texted lead. Replies are
     answered from the Texts page; the AI draft button works there as before.
Pure Python plus the ORM (no HTML); the weather service is read through `_fetch_json`, which tests replace.
"""
import json
import logging
import re
from collections import Counter
from datetime import datetime, timedelta
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import datefmt as _datefmt
from . import branding, sms, texting
from .models import Contact, Property, Prospect, StormBatch, StormEvent, StormRecipient, StormSettings

log = logging.getLogger(__name__)
URL = "https://api.weather.gov/alerts/active"
TORNADO = "Tornado Warning"
SEVERE = "Severe Thunderstorm Warning"
READY_DAYS = 7              # an event older than this is too old to text about
SEND_PER_RUN = 250
REPLY_DAYS = 7
MAX_LENGTH = 320


class StormError(Exception):
    """Something staff can read and fix. The message is shown as-is."""


def _fetch_json(url):
    req = Request(url, headers={"User-Agent": f"Topside-storms/1.0 ({getattr(settings, 'DEFAULT_FROM_EMAIL', '') or 'contact unknown'})", "Accept": "application/geo+json"})
    with urlopen(req, timeout=20) as resp:  # noqa: S310 (fixed https URL above)
        return json.loads(resp.read().decode("utf-8"))


def _num(value):
    m = re.search(r"\d+(?:\.\d+)?", str(value or ""))
    return float(m.group()) if m else None


def _when(value):
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def qualifies(props, s):
    event = props.get("event") or ""
    if event == TORNADO:
        return bool(s.include_tornado)
    if event != SEVERE:
        return False
    params = props.get("parameters") or {}
    hail = _num((params.get("maxHailSize") or [None])[0])
    wind = _num((params.get("maxWindGust") or [None])[0])
    return bool((hail is not None and hail >= float(s.min_hail_in)) or (wind is not None and wind >= s.min_wind_mph))


def poll(now=None):
    """Read the weather service and keep qualifying warnings. Never raises. Returns how many events were new."""
    now = now or timezone.now()
    s = StormSettings.current()
    if not s.enabled:
        return 0
    try:
        data = _fetch_json(f"{URL}?area={(s.state or 'AR').upper()}")
        new = 0
        for f in data.get("features", []):
            props = f.get("properties") or {}
            nws_id = (props.get("id") or f.get("id") or "")[:200]
            expires = _when(props.get("ends") or props.get("expires"))
            if not nws_id or not expires or not qualifies(props, s):
                continue
            params = props.get("parameters") or {}
            hail = _num((params.get("maxHailSize") or [None])[0])
            wind = _num((params.get("maxWindGust") or [None])[0])
            _, made = StormEvent.objects.update_or_create(nws_id=nws_id, defaults={
                "event": props.get("event", "")[:80], "headline": (props.get("headline") or "")[:300], "area": (props.get("areaDesc") or "")[:300],
                "hail_in": hail, "wind_mph": int(wind) if wind is not None else None, "onset": _when(props.get("onset") or props.get("effective")),
                "expires": expires, "geometry": json.dumps(f["geometry"]) if f.get("geometry") else ""})
            new += made
        s.last_checked_at, s.last_error = now, ""
        s.save(update_fields=["last_checked_at", "last_error"])
        return new
    except Exception as exc:                                  # noqa: BLE001  a weather outage must never stop the hourly job
        log.warning("Storm check failed: %s", exc)
        s.last_error = f"{exc.__class__.__name__}: {exc}"[:200]
        s.save(update_fields=["last_error"])
        return 0


def is_ready(event, now=None):
    now = now or timezone.now()
    return bool(event.geometry) and event.expires <= now and event.expires >= now - timedelta(days=READY_DAYS)


# ---------------------------------------------------------------- the warned area
def _rings(geometry):
    """Outer rings, as lists of (lon, lat), for a Polygon or MultiPolygon."""
    g = json.loads(geometry) if isinstance(geometry, str) else geometry
    if not g:
        return []
    polys = [g["coordinates"]] if g.get("type") == "Polygon" else g.get("coordinates", []) if g.get("type") == "MultiPolygon" else []
    return [[(p[0], p[1]) for p in poly[0]] for poly in polys if poly]


def _inside(lon, lat, ring):
    hit = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            hit = not hit
        j = i
    return hit


def audience(events, now=None, s=None):
    """
    {'people': [(contact, phone)], 'skips': Counter, 'unmapped': n}
    people = agreed to texts, not opted out, a usable number, a mapped property inside any event's area, not storm-texted lately.
    """
    now = now or timezone.now()
    s = s or StormSettings.current()
    rings = [r for e in events for r in _rings(e.geometry)]
    skips = Counter()
    if not rings:
        return {"people": [], "skips": skips, "unmapped": 0}
    lons = [p[0] for r in rings for p in r]
    lats = [p[1] for r in rings for p in r]
    props = Property.objects.filter(latitude__gte=min(lats), latitude__lte=max(lats), longitude__gte=min(lons), longitude__lte=max(lons)).select_related("contact")
    in_area = {}
    for p in props:
        if any(_inside(float(p.longitude), float(p.latitude), r) for r in rings):
            in_area.setdefault(p.contact_id, p.contact)
    recent = {sms.normalize(ph) for ph in StormRecipient.objects.filter(status="sent", sent_at__gte=now - timedelta(days=s.repeat_days)).values_list("phone", flat=True)}
    people, seen = [], set()
    for c in sorted(in_area.values(), key=lambda c: c.pk):
        phone = sms.normalize(c.phone)
        if not c.sms_consent_at:
            skips["never agreed to texts"] += 1
        elif c.sms_opt_out or texting.opted_out(phone or ""):
            skips["asked not to get texts"] += 1
        elif not phone:
            skips["no usable phone number"] += 1
        elif phone in recent:
            skips["storm-texted recently"] += 1
        elif phone in seen:
            skips["same number as someone already listed"] += 1
        else:
            seen.add(phone)
            people.append((c, phone))
    unmapped = Contact.objects.filter(sms_consent_at__isnull=False, sms_opt_out=False).exclude(properties__latitude__isnull=False).count()
    return {"people": people, "skips": skips, "unmapped": unmapped}


# ---------------------------------------------------------------- batches
def render(template, contact, events):
    brand = branding.current()
    first = ((contact.name or "").split() or [""])[0].strip().title() or "there"
    onset = max((e.onset or e.expires for e in events), default=timezone.now())
    text = (template or "").replace("{first}", first).replace("{company}", brand.company_name or "your roofer").replace("{date}", _datefmt.md_long(timezone.localtime(onset)))
    text = " ".join(text.split())
    if "stop" not in text.lower():
        text += " Reply STOP to opt out."
    return text


def make_batch(event_ids, user, now=None):
    now = now or timezone.now()
    s = StormSettings.current()
    events = [e for e in StormEvent.objects.filter(pk__in=event_ids) if is_ready(e, now)]
    if not events:
        raise StormError("Pick at least one storm that has passed and has a map area.")
    a = audience(events, now, s)
    if not a["people"]:
        raise StormError("Nobody who agreed to texts lives inside that area.")
    chosen = a["people"][: max(1, s.batch_cap)]
    with transaction.atomic():
        b = StormBatch.objects.create(message=s.message, over_cap=len(a["people"]) - len(chosen), skipped=json.dumps(dict(a["skips"])), created_by=user if getattr(user, "pk", None) else None, created_at=now)
        b.events.set(events)
        StormRecipient.objects.bulk_create([StormRecipient(batch=b, contact=c, phone=ph) for c, ph in chosen])
    return b


def check_message(message):
    text = (message or "").strip()
    if not text:
        raise StormError("Write the message first.")
    if len(text) > MAX_LENGTH:
        raise StormError(f"That message is too long ({len(text)} letters). The limit is {MAX_LENGTH}.")
    return text


def approve(batch, user, message=None, now=None):
    now = now or timezone.now()
    if batch.status != StormBatch.Status.DRAFT:
        raise StormError("That batch was already handled.")
    batch.message = check_message(message if message is not None else batch.message)
    batch.status, batch.approved_by, batch.approved_at = StormBatch.Status.APPROVED, user if getattr(user, "pk", None) else None, now
    batch.save(update_fields=["message", "status", "approved_by", "approved_at"])
    return batch


def cancel(batch):
    if batch.status in (StormBatch.Status.DONE, StormBatch.Status.CANCELLED):
        raise StormError("That batch is already finished.")
    batch.recipients.filter(status="pending").update(status="skipped", reason="batch cancelled")
    batch.status = StormBatch.Status.CANCELLED
    batch.save(update_fields=["status"])


def in_hours(now, s):
    return s.send_from_hour <= timezone.localtime(now).hour < s.send_to_hour


def send_due(now=None, limit=SEND_PER_RUN):
    """Send approved batches (in the allowed hours). Returns {'sent','failed','skipped','note'}."""
    now = now or timezone.now()
    s = StormSettings.current()
    out = {"sent": 0, "failed": 0, "skipped": 0, "note": ""}
    batches = list(StormBatch.objects.filter(status=StormBatch.Status.APPROVED).order_by("approved_at"))
    if not batches:
        return out
    if not s.enabled:
        out["note"] = "Storm texts are switched off, so approved batches are waiting."
        return out
    if not texting.auto_ready():
        out["note"] = "Texting is not switched on or not set up."
        return out
    if not in_hours(now, s):
        out["note"] = "Outside the sending hours; they will go out in the morning."
        return out
    left = limit
    for b in batches:
        events = list(b.events.all())
        for r in b.recipients.filter(status="pending").select_related("contact").order_by("id")[:left]:
            c = r.contact
            if c is None or not c.sms_consent_at or c.sms_opt_out:
                r.status, r.reason = "skipped", "no longer able to text"
                r.save(update_fields=["status", "reason"])
                out["skipped"] += 1
                left -= 1
                continue
            try:
                rec = texting.send_auto(r.phone, render(b.message, c, events), now)
            except texting.TextError as exc:
                if str(exc).startswith("Texting is not"):
                    out["note"] = str(exc)
                    return out
                held = any(w in str(exc) for w in ("asked not", "not agreed", "no usable"))
                r.status, r.reason = ("skipped" if held else "failed"), str(exc)[:200]
                r.save(update_fields=["status", "reason"])
                out["skipped" if held else "failed"] += 1
            else:
                r.status, r.sent_at, r.text = "sent", now, rec
                r.save(update_fields=["status", "sent_at", "text"])
                out["sent"] += 1
            left -= 1
        if not b.recipients.filter(status="pending").exists():
            b.status = StormBatch.Status.DONE
            b.save(update_fields=["status"])
        if left <= 0:
            break
    return out


def run_auto(now=None):
    new = poll(now)
    sent = send_due(now)
    return {"new_events": new, **sent}


# ---------------------------------------------------------------- replies
def reply_lead(number, contact, text, now=None):
    """A customer answered a storm text: make them a lead (call queue) unless they already are one. Returns the Prospect or None."""
    now = now or timezone.now()
    n = sms.normalize(number)
    got = StormRecipient.objects.filter(phone=n, status="sent", sent_at__gte=now - timedelta(days=REPLY_DAYS)).order_by("-sent_at").first()
    if not got:
        return None
    site = contact.properties.order_by("id").first()
    day = _datefmt.md(timezone.localtime(got.sent_at))
    return Prospect.objects.create(
        name=contact.name, phone=contact.phone, email=contact.email, source="Storm text", status=Prospect.Status.NEW, follow_up_on=timezone.localdate(now),
        address=site.address if site else "", city=site.city if site else "", state=site.state if site else "", zip_code=site.zip_code if site else "",
        notes=f"Answered the storm text sent {day}: {(text or '')[:300]}")
