"""
Setup > Map locations: find latitude/longitude for properties that don't have them, without a command line.
Runs in a background thread (a few thousand addresses take a while) and reports progress; the real progress is just
"how many properties have coordinates", read from the database, so it is correct even after a restart.
Lookups are polite (a short pause between them) and every failure is silent: a property that can't be found is listed and left alone.
r383: the live site runs two web workers (separate processes), so the progress lives in a small file both can read, not in one worker's memory.
Otherwise the progress page would show "not running" whenever it reached the other worker, and Start there would begin a second run.
"""
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.db import close_old_connections
from django.db.models import Q
from django.utils import timezone

from .geocoding import geocode_property
from .models import Property

log = logging.getLogger(__name__)
PAUSE = 0.2
MAX_MISSED_SHOWN = 50
STALE = timedelta(minutes=10)

_lock = threading.Lock()
BLANK = {"running": False, "tried": 0, "found": 0, "missed": [], "total": 0, "started": None, "beat": None}


def _path():
    """One file per database, so two copies of Topside on one computer (or the tests running side by side) never share it."""
    db = str(settings.DATABASES["default"].get("NAME", ""))
    return Path(tempfile.gettempdir()) / f"topside-map-locations-{hashlib.sha1(db.encode()).hexdigest()[:12]}.json"


def _when(text):
    try:
        return datetime.fromisoformat(text) if text else None
    except (TypeError, ValueError):
        return None


def _load():
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(BLANK, missed=[])
    s = dict(BLANK, missed=[])
    s.update({k: raw[k] for k in BLANK if k in raw})
    s["started"], s["beat"] = _when(s["started"]), _when(s["beat"])
    return s


def _save(s):
    out = dict(s, started=s["started"].isoformat() if s.get("started") else None, beat=s["beat"].isoformat() if s.get("beat") else None)
    tmp = _path().with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(out), encoding="utf-8")
    os.replace(tmp, _path())                                       # whole file at once: a reader never sees half of it


def _update(**changes):
    with _lock:
        s = _load()
        s.update(changes)
        _save(s)
        return s


def counts():
    total = Property.objects.count()
    missing = Property.objects.filter(Q(latitude__isnull=True) | Q(longitude__isnull=True)).count()
    return {"total": total, "missing": missing, "located": total - missing}


def status():
    with _lock:
        s = _load()
    # A thread that died without finishing (server restart) must not look busy forever.
    if s["running"] and s["beat"] and timezone.now() - s["beat"] > STALE:
        s["running"] = False
    return {**s, **counts()}


def is_running():
    return status()["running"]


def run(pause=PAUSE):
    """Locate every property still missing coordinates. Returns (found, missed ids)."""
    ids = list(Property.objects.filter(Q(latitude__isnull=True) | Q(longitude__isnull=True)).values_list("pk", flat=True))
    _update(running=True, tried=0, found=0, missed=[], total=len(ids), started=timezone.now(), beat=timezone.now())
    found, missed = 0, []
    try:
        for pk in ids:
            prop = Property.objects.filter(pk=pk).first()
            ok = False
            if prop is not None:
                try:
                    ok = geocode_property(prop)
                except Exception:  # noqa: BLE001 - one bad address must not stop the rest
                    log.exception("Map locations: property %s failed", pk)
            if ok:
                found += 1
            else:
                missed.append(pk)
            _update(tried=found + len(missed), found=found, missed=missed, beat=timezone.now())
            if pause:
                time.sleep(pause)
    finally:
        _update(running=False)
    return found, missed


def _thread():
    try:
        run()
    finally:
        close_old_connections()


def start():
    """Returns an error message, or '' once started."""
    if is_running():
        return "It is already running."
    if not counts()["missing"]:
        return "Every property already has a map location."
    _update(running=True, tried=0, found=0, missed=[], beat=timezone.now())
    threading.Thread(target=_thread, daemon=True, name="map-locations").start()
    return ""


def missed_properties():
    ids = status()["missed"][:MAX_MISSED_SHOWN]
    return list(Property.objects.filter(pk__in=ids).select_related("contact"))
