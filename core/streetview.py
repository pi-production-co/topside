"""
r400: street view of a property, facing the house.

Customer and job pages show the property from the street first; the view from above stays one click away on the customer page and
is what the roof pins page uses. With GOOGLE_MAPS_API_KEY set, the street view is embedded (Maps Embed API, no charge). Without a key
it is a link that opens Google Maps' street view in a new tab.

Facing the house: Google's Street View metadata lookup (no charge) says where the nearest street photo was taken. The heading is
the compass direction from there to the property's position. Both are saved on the property with the position they were worked out
for, so each address is looked up once, and again only if its position changes. A page looks up at most a few new addresses, with
a short timeout; anything not looked up yet still gets a street view, just facing north. A slow or failing lookup never stops a page.
"""
import logging
import math
import time
from decimal import Decimal
from urllib.error import URLError
from urllib.parse import quote, urlencode

from django.conf import settings

from . import geocoding

log = logging.getLogger(__name__)

META_URL = "https://maps.googleapis.com/maps/api/streetview/metadata"
EMBED_URL = "https://www.google.com/maps/embed/v1/streetview"
RADIUS_M = 60              # how far from the house a street photo may be
LOOKUPS_PER_PAGE = 4
PAUSE_AFTER_REFUSAL = 3600   # seconds: Google said no (the Street View Static API isn't on for the key, or over the limit); don't ask on every page
REFUSED = ("REQUEST_DENIED", "OVER_QUERY_LIMIT", "OVER_DAILY_LIMIT")
_paused_until = 0.0


def _key():
    return getattr(settings, "GOOGLE_MAPS_API_KEY", "")


def _where(prop):
    if prop.latitude is None or prop.longitude is None:
        return ""
    return f"{Decimal(prop.latitude):.6f},{Decimal(prop.longitude):.6f}"


def bearing(lat1, lng1, lat2, lng2):
    """Compass degrees (0 = north, 90 = east) from point 1 to point 2."""
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dl = math.radians(float(lng2) - float(lng1))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return round(math.degrees(math.atan2(y, x))) % 360


def look_up(prop):
    """Find the nearest street photo and the heading to the house; save it. Returns the new state, or "" if the lookup failed."""
    global _paused_until
    where, key = _where(prop), _key()
    if not where or not key or time.monotonic() < _paused_until:
        return ""
    try:
        data = geocoding._fetch_json(META_URL + "?" + urlencode({"location": where, "radius": RADIUS_M, "source": "outdoor", "key": key}))
    except (URLError, OSError, ValueError) as exc:
        log.info("street view lookup failed for property %s: %s", prop.pk, exc)
        return ""
    status = data.get("status")
    if status == "OK" and data.get("location"):
        loc = data["location"]
        prop.street_lat, prop.street_lng = geocoding._six(loc["lat"]), geocoding._six(loc["lng"])
        prop.street_heading = bearing(loc["lat"], loc["lng"], prop.latitude, prop.longitude)
        prop.street_state = "ok"
    elif status in ("ZERO_RESULTS", "NOT_FOUND"):
        prop.street_lat = prop.street_lng = prop.street_heading = None
        prop.street_state = "none"
    elif status not in REFUSED:
        return ""                                   # an odd answer (or one with no position): try again later, no pause
    else:
        log.warning("street view lookup refused (%s): is the Street View Static API on for the Google Maps key?", status)
        _paused_until = time.monotonic() + PAUSE_AFTER_REFUSAL
        return ""                                   # over the limit or refused: try again later
    prop.street_for = where
    prop.save(update_fields=["street_lat", "street_lng", "street_heading", "street_state", "street_for", "updated_at"])
    return prop.street_state


class Budget:
    """How many new lookups one page may still do."""
    def __init__(self, n=LOOKUPS_PER_PAGE):
        self.left = n


def view_for(prop, budget=None):
    """{'state': 'ok'|'none'|'', 'embed_url', 'link'} for showing the property from the street."""
    where = _where(prop)
    if where and _key() and prop.street_for != where and budget is not None and budget.left > 0:
        budget.left -= 1
        look_up(prop)
    fresh = prop.street_for == where and where
    state = prop.street_state if fresh else ""
    if fresh and state == "ok":
        at = f"{Decimal(prop.street_lat):.6f},{Decimal(prop.street_lng):.6f}"
        heading = prop.street_heading
    else:
        at, heading = where, None
    embed = link = ""
    if at and state != "none":
        q = {"location": at, "pitch": 5, "fov": 80}
        if heading is not None:
            q["heading"] = heading
        if _key():
            embed = EMBED_URL + "?" + urlencode({"key": _key(), **q}, quote_via=quote)
        link = "https://www.google.com/maps/@?" + urlencode({"api": 1, "map_action": "pano", "viewpoint": at, **({"heading": heading} if heading is not None else {})})
    return {"state": state, "embed_url": embed, "link": link}
