"""
Weather helper: a 7-day forecast for where the company works, so rainy or windy days
are flagged before a crew is sent to an open roof.

Forecast: Open-Meteo (free, no account or key). The place is the middle of your
customers' geocoded properties, or WEATHER_LAT / WEATHER_LON if you set them.
A day is "risky" at 40% chance of rain or more, or wind of 25 mph or more.
Every failure is silent (no forecast shown): a slow or unreachable service must
never break a page. Results are kept in memory for 3 hours.

The flags only warn. Rain-outs are still done on the schedule board.
"""
import json
import logging
import statistics
import time
from datetime import date, timedelta
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.urls import reverse

log = logging.getLogger(__name__)

URL = "https://api.open-meteo.com/v1/forecast"
RAIN_PERCENT = 40
WIND_MPH = 25
DAYS = 8                       # today plus a week
CACHE_SECONDS = 3 * 60 * 60
TIMEOUT_SECONDS = 4
RETRY_SECONDS = 10 * 60
_cache = {}


def _fetch_json(url):
    """GET a URL and parse JSON. Separate function so tests can replace it."""
    req = Request(url, headers={"User-Agent": "Topside-weather/1.0"})
    with urlopen(req, timeout=TIMEOUT_SECONDS) as resp:  # noqa: S310 (fixed https URL above)
        return json.loads(resp.read().decode("utf-8"))


def location():
    """(lat, lon) the forecast is for, or None when nothing is known yet."""
    lat, lon = getattr(settings, "WEATHER_LAT", None), getattr(settings, "WEATHER_LON", None)
    if lat is not None and lon is not None:
        return float(lat), float(lon)
    from .models import Property

    pts = list(Property.objects.filter(latitude__isnull=False, longitude__isnull=False).order_by("-id").values_list("latitude", "longitude")[:300])
    if not pts:
        return None
    return round(statistics.median(float(p[0]) for p in pts), 2), round(statistics.median(float(p[1]) for p in pts), 2)


def describe(day):
    parts = []
    if day["rain_pct"] >= RAIN_PERCENT:
        parts.append(f"{day['rain_pct']}% rain")
    if day["wind_mph"] >= WIND_MPH:
        parts.append(f"wind {day['wind_mph']} mph")
    return ", ".join(parts)


def forecast(today=None):
    """{date: {rain_pct, rain_in, wind_mph, risky, text}} for today and the next week; {} when unavailable."""
    if not getattr(settings, "WEATHER_ENABLED", True):
        return {}
    place = location()
    if not place:
        return {}
    key = place
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    query = urlencode({
        "latitude": place[0], "longitude": place[1], "timezone": "auto", "forecast_days": DAYS,
        "daily": "precipitation_probability_max,precipitation_sum,wind_speed_10m_max",
        "precipitation_unit": "inch", "wind_speed_unit": "mph",
    })
    try:
        daily = _fetch_json(f"{URL}?{query}")["daily"]
        out = {}
        for i, iso in enumerate(daily["time"]):
            day = {
                "rain_pct": int(round(daily["precipitation_probability_max"][i] or 0)),
                "rain_in": round(daily["precipitation_sum"][i] or 0, 2),
                "wind_mph": int(round(daily["wind_speed_10m_max"][i] or 0)),
            }
            day["text"] = describe(day)
            day["risky"] = bool(day["text"])
            out[date.fromisoformat(iso)] = day
    except (URLError, OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        log.warning("Weather forecast unavailable: %s", exc)
        _cache[key] = (time.time() - CACHE_SECONDS + RETRY_SECONDS, {})      # don't hammer a service that is down: retry in 10 minutes
        return {}
    _cache[key] = (time.time(), out)
    return out


def risky_days(today=None):
    return {d: v for d, v in forecast(today).items() if v["risky"]}


def watch(today):
    """Risky days in the next week that have weather-sensitive visits, for the dashboard card."""
    from . import moves

    rows = []
    for day, w in sorted(risky_days(today).items()):
        if day < today or day > today + timedelta(days=7):
            continue
        visits = moves.rainable_on(day)
        if not visits:
            continue
        rows.append({
            "date": day, "label": f"{day:%a} {day.month}/{day.day}", "text": w["text"], "rain_pct": w["rain_pct"],
            "count": len(visits),
            "visits": [{"id": e.pk, "kind": e.get_kind_display(), "job": e.job.job_number, "customer": e.job.primary_contact.name,
                        "url": reverse("admin:core_scheduleentry_change", args=[e.pk])} for e in visits[:6]],
            "more": max(len(visits) - 6, 0),
        })
    return rows


def today_note(today):
    """A one-line heads-up for crew when today is risky, else ''."""
    w = forecast(today).get(today)
    return f"Weather today: {w['text']}. Check with the office before starting roof work." if w and w["risky"] else ""
