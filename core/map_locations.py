"""
Setup > Map locations: find latitude/longitude for properties that don't have them, without a command line.
Runs in a background thread (a few thousand addresses take a while) and reports progress; the real progress is just
"how many properties have coordinates", read from the database, so it is correct even after a restart.
Lookups are polite (a short pause between them) and every failure is silent: a property that can't be found is listed and left alone.
"""
import logging
import threading
import time
from datetime import timedelta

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
_state = {"running": False, "tried": 0, "found": 0, "missed": [], "total": 0, "started": None, "beat": None}


def counts():
    total = Property.objects.count()
    missing = Property.objects.filter(Q(latitude__isnull=True) | Q(longitude__isnull=True)).count()
    return {"total": total, "missing": missing, "located": total - missing}


def status():
    with _lock:
        s = dict(_state, missed=list(_state["missed"]))
    # A thread that died without finishing (server restart) must not look busy forever.
    if s["running"] and s["beat"] and timezone.now() - s["beat"] > STALE:
        s["running"] = False
    return {**s, **counts()}


def is_running():
    return status()["running"]


def run(pause=PAUSE):
    """Locate every property still missing coordinates. Returns (found, missed ids)."""
    ids = list(Property.objects.filter(Q(latitude__isnull=True) | Q(longitude__isnull=True)).values_list("pk", flat=True))
    with _lock:
        _state.update(running=True, tried=0, found=0, missed=[], total=len(ids), started=timezone.now(), beat=timezone.now())
    try:
        for pk in ids:
            prop = Property.objects.filter(pk=pk).first()
            ok = False
            if prop is not None:
                try:
                    ok = geocode_property(prop)
                except Exception:  # noqa: BLE001 - one bad address must not stop the rest
                    log.exception("Map locations: property %s failed", pk)
            with _lock:
                _state["tried"] += 1
                _state["beat"] = timezone.now()
                if ok:
                    _state["found"] += 1
                else:
                    _state["missed"].append(pk)
            if pause:
                time.sleep(pause)
    finally:
        with _lock:
            _state["running"] = False
    return _state["found"], list(_state["missed"])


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
    with _lock:
        _state.update(running=True, tried=0, found=0, missed=[], beat=timezone.now())
    threading.Thread(target=_thread, daemon=True, name="map-locations").start()
    return ""


def missed_properties():
    ids = status()["missed"][:MAX_MISSED_SHOWN]
    return list(Property.objects.filter(pk__in=ids).select_related("contact"))
