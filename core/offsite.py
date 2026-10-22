"""
Off-site copies of the database backups (r182).

Backups are made on the server's own disk. When the private R2 bucket is switched on (the same four R2_* settings as the photos), every
backup is also copied into that bucket under `_backups/`, so losing the server does not lose the backups. Old copies there are thinned out
by the same rule as the ones on the disk. Nothing here can make a backup fail: a problem copying is reported as a warning and the local
backup still counts. Pure data layer (no HTML).
"""
from datetime import datetime
from pathlib import Path

from . import backup, cloud

PREFIX = "_backups/"
STALE_HOURS = backup.STALE_HOURS


def _bucket():
    return getattr(cloud.storage(), "bucket", None)


def active():
    """True when backups can be copied to the bucket."""
    return cloud.active() and _bucket() is not None


def remote_backups():
    """Newest first: [{name, size, when, kind}] for the backup zips in the bucket."""
    out = []
    for o in _bucket().objects.filter(Prefix=PREFIX):
        name = o.key[len(PREFIX):]
        m = backup.NAME_RE.match(name)
        if m:
            out.append({"name": name, "size": o.size, "when": backup.name_time(name), "kind": "safety" if m.group(1) == backup.SAFETY else "auto"})
    return sorted(out, key=lambda b: b["when"], reverse=True)


def upload(path):
    """Copy one backup zip into the bucket (replacing a same-named one)."""
    path = Path(path)
    _bucket().upload_file(str(path), PREFIX + path.name)


def delete(names):
    for n in names:
        if backup.valid_name(n):
            _bucket().Object(PREFIX + n).delete()


def prune(now=None):
    """Thin out the bucket's copies with the same rule as the disk's. Returns the names removed."""
    now = now or datetime.now()
    rows = remote_backups()
    doomed = sorted(backup.plan_prune([(b["name"], b["when"]) for b in rows if b["kind"] == "auto"], now))
    doomed += [b["name"] for b in rows if b["kind"] == "safety"][backup.KEEP_SAFETY:]
    delete(doomed)
    return doomed


def sync(now=None):
    """
    Make the bucket hold every backup that is on the disk (catches up after an outage or the first time it is switched on), then thin it out.
    Returns {'copied': n, 'failed': [(name, why)], 'pruned': n}.
    """
    have = {b["name"]: b["size"] for b in remote_backups()}
    copied, failed = 0, []
    d = backup.backup_dir(create=False)
    for b in sorted(backup.list_backups(), key=lambda b: b["when"]):
        if have.get(b["name"]) == b["size"]:
            continue
        try:
            upload(d / b["name"])
            copied += 1
        except Exception as exc:
            failed.append((b["name"], cloud._plain_error(exc)))
    pruned = []
    if not failed:
        try:
            pruned = prune(now)
        except Exception:
            pass
    return {"copied": copied, "failed": failed, "pruned": len(pruned)}


def summary():
    """What the Backups page shows: {'on', 'count', 'newest', 'stale', 'error'}."""
    if not active():
        return {"on": False, "count": 0, "newest": None, "stale": False, "error": ""}
    try:
        rows = [b for b in remote_backups() if b["kind"] == "auto"]
    except Exception as exc:
        return {"on": True, "count": 0, "newest": None, "stale": True, "error": cloud._plain_error(exc)}
    newest = rows[0] if rows else None
    stale = newest is None or (datetime.now() - newest["when"]).total_seconds() > STALE_HOURS * 3600
    return {"on": True, "count": len(rows), "newest": newest, "stale": stale, "error": ""}
