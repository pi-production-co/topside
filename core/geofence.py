"""Geofencing on the time clock (r272): where the phone was at the moment of a clock in or out, and whether that was near the job.

Record and flag only: a punch is never refused. The phone is asked for its location once, when the person taps Clock in or Clock out
(nothing is tracked in between). On a job, a punch farther from the site than the radius (allowing for the phone's own accuracy), or one where
the phone would not say, is flagged for the office to review. Shop, travel and training punches keep their location but are never flagged.
Pure data layer (no HTML); the crew pages ask for the location (core/templates/core/_geo_punch.html).
"""
from math import asin, cos, radians, sin, sqrt

from django.utils import timezone

from . import branding

FEET = 0.3048
MAX_ACCURACY_CREDIT_M = 200          # a phone that says "within 5 km" does not get to excuse a punch 5 km away
FAR, NO_LOCATION = "far", "no_location"


def enabled(request=None):
    return bool(branding.current(request).geofence_on)


def radius_m(request=None):
    return max(int(branding.current(request).geofence_feet or 500), 50) * FEET


def haversine_m(lat1, lng1, lat2, lng2):
    p1, p2 = radians(lat1), radians(lat2)
    a = sin((p2 - p1) / 2) ** 2 + cos(p1) * cos(p2) * sin(radians(lng2 - lng1) / 2) ** 2
    return 2 * 6371000 * asin(sqrt(a))


def read(data):
    """What the page sent about the phone's location: {"lat","lng","acc"} or {"err": why} or None when the page sent nothing."""
    geo = (data or {}).get("geo")
    if not isinstance(geo, dict):
        return None
    try:
        lat, lng = float(geo.get("lat")), float(geo.get("lng"))
        acc = geo.get("acc")
        acc = int(max(float(acc), 0)) if acc is not None else None
    except (TypeError, ValueError):
        return {"err": "unavailable"}
    if not (-90 <= lat <= 90 and -180 <= lng <= 180) or lat != lat or lng != lng:
        return {"err": "unavailable"}
    return {"lat": lat, "lng": lng, "acc": min(acc, 100000) if acc is not None else None}


def judge(entry, geo):
    """(distance_m or None, flag) for one punch of this entry."""
    if entry.activity != "job" or not entry.job_id:
        return None, ""
    if not geo or "err" in geo:
        return None, NO_LOCATION
    site = entry.job.site
    if site is None or site.latitude is None or site.longitude is None:
        return None, ""                                 # the job's address has no map point yet: nothing to compare with
    d = haversine_m(geo["lat"], geo["lng"], float(site.latitude), float(site.longitude))
    credit = min(geo.get("acc") or 0, MAX_ACCURACY_CREDIT_M)
    return int(d), (FAR if d - credit > radius_m() else "")


def apply(entry, phase, geo):
    """Save the punch's location and flag. phase is "in" or "out". Never raises: the punch has already happened."""
    try:
        if not enabled():
            return
        dist, flag = judge(entry, geo)
        good = bool(geo) and "err" not in geo
        if good:
            setattr(entry, f"{phase}_lat", geo["lat"])
            setattr(entry, f"{phase}_lng", geo["lng"])
            setattr(entry, f"{phase}_accuracy_m", geo.get("acc"))
        setattr(entry, f"{phase}_distance_m", dist)
        rank = {"": 0, NO_LOCATION: 1, FAR: 2}
        if rank[flag] > rank.get(entry.geo_flag, 0):
            entry.geo_flag = flag
            entry.geo_reviewed_at = None
        entry.save(update_fields=[f"{phase}_lat", f"{phase}_lng", f"{phase}_accuracy_m", f"{phase}_distance_m", "geo_flag", "geo_reviewed_at", "updated_at"])
    except Exception:                                    # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception("Could not save the punch location")


def miles(m):
    return f"{m / 1609.34:.1f} mi" if m >= 800 else f"{int(round(m / FEET))} ft"


def label(entry):
    """One short line for the office list."""
    if entry.activity != "job" or entry.source != "clock":
        return ""
    parts = []
    for phase, word in (("in", "In"), ("out", "Out")):
        if phase == "out" and not entry.clock_out:
            continue
        d, has = getattr(entry, f"{phase}_distance_m"), getattr(entry, f"{phase}_lat") is not None
        if d is not None:
            parts.append(f"{word}: {miles(d)}")
        elif has:
            parts.append(f"{word}: located")
        else:
            parts.append(f"{word}: no location")
    return ", ".join(parts)


def review(queryset, now=None):
    return queryset.filter(geo_flag__gt="", geo_reviewed_at__isnull=True).update(geo_reviewed_at=now or timezone.now())
