"""
Turn a street address into latitude/longitude so aerial views point at the right roof.

Uses the US Census Bureau geocoder (free, no account or key, US addresses only).
If a GOOGLE_MAPS_API_KEY is configured and the Census doesn't recognize an address,
Google's geocoder is tried next. Every failure is silent and returns None: a slow or
unreachable service must never stop someone from saving a property.
"""
import json
import logging
from decimal import ROUND_HALF_UP, Decimal
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 4
ADDRESS_FIELDS = {"address", "city", "state", "zip_code"}
CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
GOOGLE_URL = "https://maps.googleapis.com/maps/api/geocode/json"


def _fetch_json(url):
    """GET a URL and parse JSON. Separate function so tests can replace it."""
    req = Request(url, headers={"User-Agent": "RoofingCRM-geocoder/1.0"})
    with urlopen(req, timeout=TIMEOUT_SECONDS) as resp:  # noqa: S310 (fixed https URLs above)
        return json.loads(resp.read().decode("utf-8"))


def _six(value):
    return Decimal(str(value)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def _census(address):
    url = CENSUS_URL + "?" + urlencode({"address": address, "benchmark": "Public_AR_Current", "format": "json"})
    matches = _fetch_json(url).get("result", {}).get("addressMatches") or []
    if not matches:
        return None
    c = matches[0]["coordinates"]
    return _six(c["y"]), _six(c["x"])


def _google(address):
    key = getattr(settings, "GOOGLE_MAPS_API_KEY", "")
    if not key:
        return None
    data = _fetch_json(GOOGLE_URL + "?" + urlencode({"address": address, "key": key}))
    results = data.get("results") or []
    if data.get("status") != "OK" or not results:
        return None
    loc = results[0]["geometry"]["location"]
    return _six(loc["lat"]), _six(loc["lng"])


def geocode_address(address):
    """'123 Main St, Conway, AR 72032' -> (Decimal lat, Decimal lng) or None."""
    address = (address or "").strip()
    if not address:
        return None
    for lookup in (_census, _google):
        try:
            found = lookup(address)
        except (URLError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            log.warning("Geocoding via %s failed for %r: %s", lookup.__name__, address, exc)
            continue
        if found:
            return found
    return None


def needs_geocode(prop, changed_fields=()):
    """
    True when a property should be (re)located: it has no coordinates yet, or its
    address changed. Coordinates someone typed in by hand are never overwritten.
    """
    changed = set(changed_fields)
    if {"latitude", "longitude"} & changed:
        return False
    if prop.latitude is None or prop.longitude is None:
        return True
    return bool(ADDRESS_FIELDS & changed)


def geocode_property(prop):
    """Look up and save a property's coordinates. Returns True if it was located."""
    from .customers import full_address

    found = geocode_address(full_address(prop))
    if not found:
        return False
    prop.latitude, prop.longitude = found
    prop.save(update_fields=["latitude", "longitude", "updated_at"])
    from . import streetview
    streetview.look_up(prop)                         # r400: which way the street view faces; a failure is fine, pages look again later
    return True
