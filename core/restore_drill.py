"""
Restore drills (r349): prove, on a schedule, that a backup can really be restored.

A drill (core/backup.py drill_restore) loads a backup into a brand-new scratch database in a separate process, checks the numbers and the links, and deletes it. This module runs it in the
background from the Backups page, records each run (RestoreTest), and answers "have backups been proven lately?" for the Backups page, the Setup hub and the weekly executive summary.

A backup nobody has restored is a hope, not a backup. The drill is meant to be run about once a month, and the reminders start after STALE_DAYS.
"""
import logging
import threading
from datetime import timedelta

from django.utils import timezone

from . import backup
from .models import RestoreTest

log = logging.getLogger(__name__)

STALE_DAYS = 35
RUNNING_STALE = timedelta(minutes=45)           # a drill still "running" after this was cut off (the server restarted): it is marked failed so a new one can start


class DrillError(Exception):
    """Something to tell the person in words (a drill is already running, no such backup)."""


def newest_name():
    b = backup.last_backup()
    return b["name"] if b else None


def _clear_stale(now):
    RestoreTest.objects.filter(status=RestoreTest.Status.RUNNING, started_at__lt=now - RUNNING_STALE).update(
        status=RestoreTest.Status.FAILED, finished_at=now, message="The drill was cut off (the server restarted, or it ran too long). Run it again.")


def start(name=None, user=None, sync=False):
    """Begin a drill on the named backup (the newest when none is named). Returns the RestoreTest row. With sync=True it finishes before returning (tests, the command line)."""
    now = timezone.now()
    _clear_stale(now)
    name = name or newest_name()
    if not name or not backup.valid_name(name) or not (backup.backup_dir() / name).is_file():
        raise DrillError("There is no backup to test yet. Make one first.")
    if RestoreTest.objects.filter(status=RestoreTest.Status.RUNNING).exists():
        raise DrillError("A restore drill is already running. It takes a few minutes.")
    row = RestoreTest.objects.create(backup_name=name, started_at=now, run_by=user if getattr(user, "pk", None) else None)
    if sync:
        run(row.pk)
    else:
        threading.Thread(target=_thread, args=(row.pk,), daemon=True, name=f"restore-drill-{row.pk}").start()
    return row


def _thread(pk):
    from django.db import close_old_connections
    try:
        run(pk)
    finally:
        close_old_connections()


def run(pk):
    """Do the drill for one row and record how it went. Never raises."""
    row = RestoreTest.objects.get(pk=pk)
    try:
        result = backup.drill_restore(backup.backup_dir() / row.backup_name)
        row.status, row.records, row.kinds, row.seconds = RestoreTest.Status.PASSED, result["records"], result["kinds"], result["seconds"]
        row.message = ("The file opened and passed its integrity check." if result["kind"] == "file" else "Every kind of record came back in the right number and no link was broken.")
    except backup.BackupError as e:
        row.status, row.message = RestoreTest.Status.FAILED, str(e)[:500]
    except Exception as e:                                           # noqa: BLE001 - the page must show what happened, not crash
        log.exception("Restore drill failed")
        row.status, row.message = RestoreTest.Status.FAILED, f"{type(e).__name__}: {e}"[:500]
    row.finished_at = timezone.now()
    row.save()
    return row


def summary(now=None):
    """{'last', 'last_ok', 'age_days', 'running', 'overdue', 'why', 'history'} for the Backups page and the reminders."""
    now = now or timezone.now()
    _clear_stale(now)
    last = RestoreTest.objects.first()
    last_ok = RestoreTest.objects.filter(status=RestoreTest.Status.PASSED).first()
    age = (now - last_ok.finished_at).days if last_ok and last_ok.finished_at else None
    has_backups = bool(backup.list_backups())
    why = ""
    if has_backups:
        if last_ok is None:
            why = "A backup has never been test-restored."
        elif last and last.status == RestoreTest.Status.FAILED and (last.started_at > last_ok.started_at):
            why = "The last restore drill failed."
        elif age is not None and age > STALE_DAYS:
            why = f"The last passed restore drill was {age} days ago."
    return {"last": last, "last_ok": last_ok, "age_days": age, "running": RestoreTest.objects.filter(status=RestoreTest.Status.RUNNING).exists(), "overdue": bool(why), "why": why,
            "history": list(RestoreTest.objects.all()[:6]), "has_backups": has_backups}


def overdue(now=None):
    return summary(now)["overdue"]
