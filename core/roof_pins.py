"""
Roof pins: drop numbered pins on a picture of the roof (leaks, damage, drains...) so the next crew can find them.

A roof plan is any picture of the roof, uploaded per job (or per building): a measurement diagram, a drone shot, a sketch,
or a photo already on the job. A pin is a spot on that picture (a fraction across and down, so it stays put at any size),
with a kind, a note, an optional photo, and the phone's GPS position when it was dropped. Pins are marked fixed, not deleted.

Who: anyone who may see the job's photos may look; anyone who may add photos may add, move, edit and fix pins
(office, estimators, and crew with a visit on the job). Removing a pin is for the person who dropped it (within a day) or anyone who may delete job files.
Pure data layer (no HTML) so it can be unit-tested.
"""
import math
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from . import photos
from .models import JobFile, RoofPin, RoofPlan

MAX_PINS_PER_PLAN = 200
MAX_PLANS_PER_JOB = 12
NOTE_MAX = 1000
DELETE_WINDOW = timedelta(hours=24)
PHOTO_TAG = {"leak": "leak", "flashing": "flashing"}          # every other kind is filed under "damage"


SAT_SIZE = 640                      # the picture Google sends is 640 x 640 (drawn at double density), so pins are fractions of that square
SAT_MIN_ZOOM, SAT_MAX_ZOOM, SAT_DEFAULT_ZOOM = 16, 20, 19      # 19 shows a whole house or a mid-size building; zoom in while a view has no pins
STATIC_URL = "https://maps.googleapis.com/maps/api/staticmap"


class PinError(Exception):
    """Something the person can fix; the message is shown as-is."""


KINDS = [(k, label) for k, label in RoofPin.Kind.choices]
KIND_KEYS = {k for k, _ in KINDS}


# ---- who may do what ----------------------------------------------------------------
def can_view(user, job):
    return photos.can_view(user, job)


def can_add(user, job):
    return photos.can_add(user, job)


def can_remove(user, pin, now=None):
    if user.has_perm("core.delete_jobfile"):
        return True
    now = now or timezone.now()
    return pin.created_by_id is not None and pin.created_by_id == user.pk and now - pin.created_at <= DELETE_WINDOW


# ---- plans --------------------------------------------------------------------------
def create_plan(job, user, name="", upload=None, photo_id=None, building=None):
    if RoofPlan.objects.filter(job=job).count() >= MAX_PLANS_PER_JOB:
        raise PinError(f"A job can have up to {MAX_PLANS_PER_JOB} roof pictures.")
    if upload is None and photo_id:
        src = JobFile.objects.filter(pk=photo_id, job=job, kind=JobFile.Kind.PHOTO).first()
        if not src:
            raise PinError("That photo is not on this job.")
        with src.file.open("rb") as fh:
            main, _ = _process(fh)
    elif upload is not None:
        main, _ = _process(upload)
    else:
        raise PinError("Choose a picture of the roof first.")
    if building is not None and building.property_id != job.site_id:
        building = None
    plan = RoofPlan(job=job, building=building, name=" ".join((name or "").split())[:100] or f"Roof {RoofPlan.objects.filter(job=job).count() + 1}",
                    created_by=user if getattr(user, "pk", None) else None)
    plan.image.save(photos.uuid.uuid4().hex + ".jpg", ContentFile(main), save=False)
    plan.save()
    return plan


# ---- satellite view (loaded live from Google; the imagery is never saved) -----------------
def satellite_ready():
    return bool(getattr(settings, "GOOGLE_MAPS_API_KEY", ""))


def satellite_url(lat, lng, zoom, size=SAT_SIZE):
    """Always a square, so a pin's fractions are the same at any size."""
    q = {"center": f"{lat:.6f},{lng:.6f}", "zoom": int(zoom), "size": f"{size}x{size}", "scale": 2, "maptype": "satellite",
         "key": getattr(settings, "GOOGLE_MAPS_API_KEY", "")}
    return STATIC_URL + "?" + urlencode(q)


def _num(value, lo, hi, what):
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise PinError(f"Choose the spot on the map first ({what}).")
    if v != v or not (lo <= v <= hi):
        raise PinError(f"That {what} is not valid.")
    return v


def _view(lat, lng, zoom):
    zoom = int(_num(zoom, SAT_MIN_ZOOM, SAT_MAX_ZOOM, "zoom"))
    return round(_num(lat, -85, 85, "latitude"), 6), round(_num(lng, -180, 180, "longitude"), 6), zoom


def shift_view(lat, lng, zoom, dx, dy):
    """The centre after moving the view by dx, dy fractions of the picture (right and down are positive). Same maths the page uses."""
    scale = 256 * 2 ** zoom
    px = (lng + 180) / 360 * scale + dx * SAT_SIZE
    sin = math.sin(math.radians(lat))
    py = (0.5 - math.log((1 + sin) / (1 - sin)) / (4 * math.pi)) * scale + dy * SAT_SIZE
    new_lng = px / scale * 360 - 180
    new_lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * py / scale))))
    return round(new_lat, 6), round(new_lng, 6)


def fraction_for(center_lat, center_lng, zoom, lat, lng):
    """Where a GPS position falls on the satellite picture as (x, y) fractions; may be outside 0..1 if the person is off the frame."""
    scale = 256 * 2 ** zoom

    def world(la, lo):
        s = math.sin(math.radians(la))
        return (lo + 180) / 360 * scale, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * scale
    cx, cy = world(center_lat, center_lng)
    px, py = world(lat, lng)
    return 0.5 + (px - cx) / SAT_SIZE, 0.5 + (py - cy) / SAT_SIZE


def create_satellite_plan(job, user, lat, lng, zoom, name="", building=None):
    if not satellite_ready():
        raise PinError("Satellite views are not turned on (no Google Maps key is set on the server).")
    if RoofPlan.objects.filter(job=job).count() >= MAX_PLANS_PER_JOB:
        raise PinError(f"A job can have up to {MAX_PLANS_PER_JOB} roof pictures.")
    lat, lng, zoom = _view(lat, lng, zoom)
    if building is not None and building.property_id != job.site_id:
        building = None
    count = RoofPlan.objects.filter(job=job).count() + 1
    return RoofPlan.objects.create(job=job, building=building, name=" ".join((name or "").split())[:100] or f"Satellite {count}", source="satellite",
                                   center_lat=lat, center_lng=lng, zoom=zoom, created_by=user if getattr(user, "pk", None) else None)


def reframe(plan, lat, lng, zoom):
    """Move or zoom a satellite view. Only while it has no pins, because pins are positions on the frame."""
    if plan.source != "satellite":
        raise PinError("Only a satellite view can be reframed.")
    if plan.pins.exists():
        raise PinError("This view already has pins, so it is locked. Add a new satellite view instead.")
    plan.center_lat, plan.center_lng, plan.zoom = _view(lat, lng, zoom)
    plan.save(update_fields=["center_lat", "center_lng", "zoom", "updated_at"])
    return plan


def job_center(job):
    """Where to point the satellite view for this job: the address's saved position, else look it up once and save it."""
    site = job.site
    if site.latitude is not None and site.longitude is not None:
        return float(site.latitude), float(site.longitude)
    from . import geocoding
    found = geocoding.geocode_address(", ".join(x for x in [site.address, site.city, site.state, site.zip_code] if x))
    if not found:
        return None
    site.latitude, site.longitude = found
    site.save(update_fields=["latitude", "longitude", "updated_at"])
    return float(found[0]), float(found[1])


def ensure_first_view(job, user):
    """A job nobody has drawn on yet gets a satellite view centred on its address, so the page opens on the roof instead of asking for a picture.
    The framing can be adjusted until the first pin goes on. Returns the new plan, or None when there was nothing to do."""
    if not (satellite_ready() and can_add(user, job)) or RoofPlan.objects.filter(job=job).exists():
        return None
    centre = job_center(job)
    if not centre:
        return None
    return create_satellite_plan(job, user, centre[0], centre[1], SAT_DEFAULT_ZOOM, name="Roof")


def overview(job, user):
    """What the job overview shows at the top: the roof (satellite or the first uploaded picture) with its open pins, or None.
    Nothing is saved or looked up here; a job with no view yet shows its address from the position already on the property."""
    if not can_view(user, job):
        return None
    plans = list(RoofPlan.objects.filter(job=job))
    plan = next((p for p in plans if p.source == "satellite"), None) or (plans[0] if plans else None)
    image, pins = "", []
    if plan is not None and plan.source == "satellite" and satellite_ready():
        image = satellite_url(plan.center_lat, plan.center_lng, plan.zoom, 400)
    elif plan is not None and plan.image:
        image = plan.image.url
    elif plan is None and satellite_ready() and job.site.latitude is not None and job.site.longitude is not None:
        image = satellite_url(float(job.site.latitude), float(job.site.longitude), SAT_DEFAULT_ZOOM, 400)
    if not image:
        return None
    if plan is not None:
        pins = [{"number": p.number, "left": round(p.x * 100, 2), "top": round(p.y * 100, 2)} for p in plan.pins.filter(status="open")]
    return {"image": image, "pins": pins, "open": len(pins), "has_plan": plan is not None}


def _process(fh):
    try:
        return photos.process_image(fh)
    except photos.PhotoError as exc:
        raise PinError(str(exc)) from exc


def delete_plan(plan):
    if plan.image:
        plan.image.delete(save=False)
    plan.delete()


# ---- pins ---------------------------------------------------------------------------
def _fraction(value, name):
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise PinError("Tap the spot on the picture first.")
    if not (0.0 <= f <= 1.0) or f != f:
        raise PinError("That spot is outside the picture.")
    return round(f, 5)


def _kind(value):
    value = (value or "leak").strip()
    if value not in KIND_KEYS:
        raise PinError("Pick what kind of spot this is.")
    return value


def _note(value):
    note = (value or "").strip()
    if len(note) > NOTE_MAX:
        raise PinError(f"Keep the note under {NOTE_MAX} characters.")
    return note


def _coords(lat, lng, acc):
    la, lo = photos._clean_coord(lat, 90), photos._clean_coord(lng, 180)
    if la is None or lo is None:
        return None, None, None
    try:
        a = float(acc)
        a = a if 0 <= a < 100000 else None
    except (TypeError, ValueError):
        a = None
    return la, lo, a


def add_pin(plan, user, x, y, kind="leak", note="", lat=None, lng=None, accuracy=None, upload=None):
    x, y, kind, note = _fraction(x, "x"), _fraction(y, "y"), _kind(kind), _note(note)
    la, lo, acc = _coords(lat, lng, accuracy)
    with transaction.atomic():
        locked = list(RoofPin.objects.select_for_update().filter(plan=plan).values_list("number", flat=True))
        if len(locked) >= MAX_PINS_PER_PLAN:
            raise PinError(f"A roof picture can hold up to {MAX_PINS_PER_PLAN} pins.")
        number = (max(locked) if locked else 0) + 1
        pin = RoofPin.objects.create(plan=plan, number=number, x=x, y=y, kind=kind, note=note, latitude=la, longitude=lo, accuracy_m=acc,
                                     created_by=user if getattr(user, "pk", None) else None)
    if upload is not None:
        try:
            pin.photo = photos.save_photo(plan.job, user, upload, tags=PHOTO_TAG.get(kind, "damage"), caption=f"Pin {number} on {plan.name}: {pin.get_kind_display()}",
                                          lat=la, lng=lo)
            pin.save(update_fields=["photo", "updated_at"])
        except photos.PhotoError as exc:
            pin.delete()
            raise PinError(str(exc)) from exc
    return pin


def update_pin(pin, kind=None, note=None, x=None, y=None):
    if kind is not None:
        pin.kind = _kind(kind)
    if note is not None:
        pin.note = _note(note)
    if x is not None or y is not None:
        pin.x, pin.y = _fraction(x, "x"), _fraction(y, "y")
    pin.save()
    return pin


def set_fixed(pin, user, fixed, now=None):
    if fixed:
        pin.status, pin.fixed_at, pin.fixed_by = RoofPin.Status.FIXED, now or timezone.now(), user if getattr(user, "pk", None) else None
    else:
        pin.status, pin.fixed_at, pin.fixed_by = RoofPin.Status.OPEN, None, None
    pin.save()
    return pin


# ---- what the page and the job overview show ------------------------------------------
def _who(user):
    return (user.get_full_name() or user.get_username()) if user else ""


def _when(dt):
    d = timezone.localtime(dt)
    return f"{d:%b} {d.day}, {d.hour % 12 or 12}:{d:%M} {'AM' if d.hour < 12 else 'PM'}"


def pin_dict(pin, user, now=None):
    return {
        "id": pin.pk, "number": pin.number, "x": pin.x, "y": pin.y, "kind": pin.kind, "kind_label": pin.get_kind_display(), "note": pin.note,
        "status": pin.status, "who": _who(pin.created_by), "when": _when(pin.created_at),
        "fixed_by": _who(pin.fixed_by), "fixed_when": _when(pin.fixed_at) if pin.fixed_at else "",
        "lat": pin.latitude, "lng": pin.longitude, "accuracy": pin.accuracy_m,
        "photo": (pin.photo.thumb.url if pin.photo_id and pin.photo.thumb else pin.photo.file.url) if pin.photo_id else "",
        "photo_full": pin.photo.file.url if pin.photo_id else "",
        "can_remove": can_remove(user, pin, now),
    }


def plan_dict(plan, user):
    now = timezone.now()
    sat = plan.source == "satellite"
    return {"id": plan.pk, "name": plan.name, "image": satellite_url(plan.center_lat, plan.center_lng, plan.zoom) if sat and satellite_ready() else (plan.image.url if plan.image else ""),
            "satellite": sat, "lat": plan.center_lat, "lng": plan.center_lng, "zoom": plan.zoom, "locked": bool(sat and plan.pins.exists()), "building": plan.building.name if plan.building_id else "",
            "pins": [pin_dict(p, user, now) for p in plan.pins.select_related("created_by", "fixed_by", "photo")]}


def counts(job):
    """{'plans': n, 'open': n, 'fixed': n} for the job overview."""
    pins = RoofPin.objects.filter(plan__job=job)
    return {"plans": RoofPlan.objects.filter(job=job).count(), "open": pins.filter(status="open").count(), "fixed": pins.filter(status="fixed").count()}
