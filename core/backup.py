"""
Backups: a dated zip of the database (optionally the uploaded files too).

* The copy is taken with SQLite's own backup call, so it is safe while people are
  using the CRM, and it is checked (integrity check + row counts) before it counts.
* Old backups are thinned out automatically: everything for 14 days, then one a
  week for ~2 months, then one a month for a year. The newest is never removed.
* Restoring first makes a "before-restore" backup of what is there now.

No HTML in here, so it can be unit-tested.
"""
import json
import re
import shutil
import sqlite3
import time
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.db import connection, transaction

AUTO = "crm-backup"
SAFETY = "before-restore"
NAME_RE = re.compile(r"^(crm-backup|before-restore)-(\d{8})-(\d{6})\.zip$")
KEEP_ALL_DAYS = 14
KEEP_WEEKLY_DAYS = 60
KEEP_MONTHLY_DAYS = 365
KEEP_SAFETY = 3
STALE_HOURS = 36


class BackupError(Exception):
    pass


@dataclass
class Result:
    path: Path
    size: int
    tables: int
    rows: int
    warnings: list = field(default_factory=list)
    pruned: list = field(default_factory=list)


# ---- locations --------------------------------------------------------------
def backup_dir(create=True):
    d = Path(getattr(settings, "BACKUP_DIR", Path(settings.BASE_DIR) / "backups"))
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def extra_dir():
    d = getattr(settings, "BACKUP_EXTRA_DIR", "")
    return Path(d) if d else None


def can_manage(request):
    """Owner-only (the same permission that guards Branding)."""
    return request.user.has_perm("core.change_brandsettings")


def has_media():
    root = Path(settings.MEDIA_ROOT)
    return root.is_dir() and any(f.is_file() for f in root.rglob("*"))


def _in_memory():
    name = str(connection.settings_dict["NAME"])
    return ":memory:" in name or "mode=memory" in name


def _snapshot_to(path):
    """Write a consistent copy of the live database to the file `path`."""
    if _in_memory():                                 # the test database only
        connection.ensure_connection()
        Path(path).write_bytes(connection.connection.serialize())
        return
    dest = sqlite3.connect(str(path))
    # A separate read connection: consistent even while the CRM is being used, and unaffected by Django's own transactions.
    src = sqlite3.connect(str(connection.settings_dict["NAME"]), timeout=30)
    try:
        src.backup(dest)
    finally:
        src.close()
        dest.close()


def is_sqlite():
    return connection.vendor == "sqlite"


def valid_name(name):
    """Only our own file names: blocks '../' tricks in the download link."""
    return bool(NAME_RE.match(name or ""))


def name_time(name):
    m = NAME_RE.match(name)
    if not m:
        return None
    return datetime.strptime(m.group(2) + m.group(3), "%Y%m%d%H%M%S")


# ---- checking a database file -----------------------------------------------
def check_db(conn):
    """(tables, rows) for an open sqlite connection; raises BackupError if it is damaged."""
    res = conn.execute("PRAGMA integrity_check").fetchall()
    if res != [("ok",)]:
        raise BackupError("The database copy failed its integrity check: " + "; ".join(r[0] for r in res[:3]))
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    rows = sum(conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables)
    return len(tables), rows


def check_db_file(path):
    conn = sqlite3.connect(str(path))
    try:
        return check_db(conn)
    except sqlite3.DatabaseError as e:
        raise BackupError(f"That file is not a usable database ({e}).")
    finally:
        conn.close()


# ---- the portable (JSON) format --------------------------------------------
# Works with any database, so it is what PostgreSQL backups use and what carries data from SQLite to PostgreSQL.
JSON_EXCLUDE = ["contenttypes", "auth.permission", "sessions", "admin.logentry"]


def _iter_json(path, block=1 << 20):
    """
    Yield the objects of a JSON array file one at a time, without ever holding the whole file in memory.
    A backup can be large and a small server has little memory; reading it whole (as json.load does) needs many times its size.
    Raises ValueError if the file is not a JSON array of objects.
    """
    dec = json.JSONDecoder()
    with open(path, encoding="utf-8") as f:
        buf = ""
        eof = False

        def more():
            nonlocal buf, eof
            piece = f.read(block)
            if piece:
                buf += piece
            else:
                eof = True

        def skip(i, chars):
            nonlocal buf
            while True:
                while i < len(buf) and buf[i] in chars:
                    i += 1
                if i < len(buf) or eof:
                    return i
                buf = buf[i:]
                i = 0
                more()

        i = skip(0, " \t\r\n\ufeff")
        if i >= len(buf) or buf[i] != "[":
            raise ValueError("not a JSON array")
        i += 1
        while True:
            i = skip(i, " \t\r\n,")
            if i >= len(buf):
                raise ValueError("the file ends early")
            if buf[i] == "]":
                return
            while True:
                try:
                    obj, end = dec.raw_decode(buf, i)
                    break
                except ValueError:
                    if eof:
                        raise
                    buf = buf[i:]
                    i = 0
                    more()
            if not isinstance(obj, dict) or "model" not in obj:
                raise ValueError("an entry is not a record")
            yield obj
            i = end


def _scan_json(path):
    """({model: how many}, total records) read in a streaming way. Raises ValueError if unreadable or empty."""
    counts = {}
    total = 0
    for d in _iter_json(path):
        counts[d["model"]] = counts.get(d["model"], 0) + 1
        total += 1
    if not total:
        raise ValueError("no records")
    return counts, total


def _dump_json(path):
    with open(path, "w", encoding="utf-8") as f:
        call_command("dumpdata", exclude=JSON_EXCLUDE, use_natural_foreign_keys=True, stdout=f, verbosity=0)
    counts, total = _scan_json(path)                 # prove it reads back
    return len(counts), total


LOAD_CHUNK = 1500   # records per small file when loading


def _load_json(path):
    """
    Replace everything with the contents of the JSON file. All or nothing.
    The file is cut into small pieces first and Django loads the pieces in one go (so the usual
    "check links at the end" still works), which keeps memory low even for a big backup.
    """
    from django.contrib.auth.models import Group
    path = Path(path)
    pieces = []
    try:
        batch = []

        def flush_batch():
            if batch:
                piece = path.with_name(f"{path.stem}-part{len(pieces):05d}.json")
                piece.write_text(json.dumps(batch), encoding="utf-8")
                pieces.append(str(piece))
                batch.clear()

        for obj in _iter_json(path):
            batch.append(obj)
            if len(batch) >= LOAD_CHUNK:
                flush_batch()
        flush_batch()
        with transaction.atomic():
            call_command("flush", interactive=False, verbosity=0)
            Group.objects.all().delete()                 # the fresh role groups; the backup carries the real ones
            call_command("loaddata", *pieces, verbosity=0)
    finally:
        for piece in pieces:
            try:
                Path(piece).unlink()
            except OSError:
                pass


class _RollBack(Exception):
    pass


def test_restore(path):
    """
    Prove a backup can be loaded without keeping anything: the real load runs inside a transaction that is always undone.
    Returns {"records": n, "models": k, "kind": "portable"|"file"}. Raises BackupError if it would not load or the counts differ.
    Needs a quiet moment on a busy site: other users wait a few seconds while the test runs.
    """
    from django.apps import apps
    path = Path(path)
    if not path.is_file():
        raise BackupError(f"No such file: {path}")
    verify_zip(path)
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
    with tempfile.TemporaryDirectory() as tmp:
        if "data.json" not in names:
            if not is_sqlite():
                raise BackupError("That backup is an SQLite file copy, which cannot be loaded into this database.")
            with zipfile.ZipFile(path) as z:
                z.extract("db.sqlite3", tmp)
            tables, rows = check_db_file(Path(tmp) / "db.sqlite3")
            if tables == 0:
                raise BackupError("That backup has no tables in it.")
            return {"records": rows, "models": tables, "kind": "file"}
        with zipfile.ZipFile(path) as z:
            z.extract("data.json", tmp)
        snap = Path(tmp) / "data.json"
        try:
            expected, total_records = _scan_json(snap)
        except ValueError:
            raise BackupError("The data inside that backup is not readable.")
        problem = ""
        try:
            with transaction.atomic():
                _load_json(snap)
                for label, n in expected.items():
                    if not (label.startswith("core.") or label in ("auth.user", "auth.group")):
                        continue
                    have = apps.get_model(label).objects.count()
                    if have != n:
                        problem = f"{label}: the backup has {n}, the test load made {have}."
                        break
                raise _RollBack()                       # always undo
        except _RollBack:
            pass
        except Exception as e:
            raise BackupError(f"The backup could not be loaded (nothing was changed): {e}")
        if problem:
            raise BackupError("The backup loaded but the numbers did not match (nothing was changed). " + problem)
        return {"records": total_records, "models": len(expected), "kind": "portable"}


# ---- the restore drill: load a backup into a scratch database that is thrown away (r349) -------------------------------------------------------
DRILL_ENV = "TOPSIDE_DRILL_DB"
DRILL_TIMEOUT = 30 * 60


def drill_restore(path):
    """
    The real test of a backup. Loads it into a brand-new scratch database (the tables built from this version of the code, then the backup's records loaded in), checks that every kind of
    record came back in the right number and that no link is broken, then deletes the scratch database.

    It runs in a SEPARATE PROCESS whose only database is the scratch file (settings read TOPSIDE_DRILL_DB), so nothing in it can read or change the live database, not even a migration
    that forgets which database it was given. Nobody waits and nothing live is touched.
    Returns {"records": n, "kinds": k, "kind": "portable"|"file", "seconds": s}. Raises BackupError (saying what went wrong) when the backup cannot be restored.
    """
    import os
    import subprocess
    import sys
    started = time.time()
    path = Path(path)
    if not path.is_file():
        raise BackupError(f"No such file: {path}")
    verify_zip(path)
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
    with tempfile.TemporaryDirectory(prefix="topside-drill-") as tmp:
        if "data.json" not in names:                        # an SQLite file copy: all that can be proven is that it opens and its own integrity check passes
            with zipfile.ZipFile(path) as z:
                z.extract("db.sqlite3", tmp)
            tables, rows = check_db_file(Path(tmp) / "db.sqlite3")
            if tables == 0:
                raise BackupError("That backup has no tables in it.")
            return {"records": rows, "kinds": tables, "kind": "file", "seconds": round(time.time() - started, 1)}
        with zipfile.ZipFile(path) as z:
            z.extract("data.json", tmp)
        snap = Path(tmp) / "data.json"
        try:
            _scan_json(snap)
        except ValueError:
            raise BackupError("The data inside that backup is not readable.")
        env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL", "CRM_AUTO_BACKUP")}
        env[DRILL_ENV] = str(Path(tmp) / "drill.sqlite3")
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            done = subprocess.run([sys.executable, str(Path(settings.BASE_DIR) / "manage.py"), "drill_worker", str(snap)], env=env, cwd=str(settings.BASE_DIR),
                                  capture_output=True, text=True, timeout=DRILL_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise BackupError(f"The drill took longer than {DRILL_TIMEOUT // 60} minutes and was stopped. Nothing live was touched.")
        lines = [ln for ln in (done.stdout or "").splitlines() if ln.startswith("DRILL ")]
        try:
            result = json.loads(lines[-1][len("DRILL "):]) if lines else {}
        except ValueError:
            result = {}
        if done.returncode != 0 or not result.get("ok"):
            why = result.get("error") or (done.stderr or "").strip().splitlines()[-1:] or ["the scratch copy could not be built"]
            raise BackupError(f"The backup could not be restored into a scratch copy: {why if isinstance(why, str) else why[0]}")
    return {"records": result["records"], "kinds": result["kinds"], "kind": "portable", "seconds": round(time.time() - started, 1)}


# ---- making a backup --------------------------------------------------------
def make_backup(include_media=False, prefix=AUTO, now=None, prune=True, portable=None):
    """
    portable=True makes the JSON format (any database; needed to move SQLite -> PostgreSQL).
    Default: a SQLite file copy on SQLite, JSON on anything else.
    """
    if portable is None:
        portable = not is_sqlite()
    if not portable and not is_sqlite():
        raise BackupError("A file-copy backup only works with SQLite.")
    now = now or datetime.now()
    stamp = now.strftime("%Y%m%d-%H%M%S")
    out_dir = backup_dir()
    final = out_dir / f"{prefix}-{stamp}.zip"
    if final.exists():
        raise BackupError("A backup with that timestamp already exists. Try again in a second.")
    with tempfile.TemporaryDirectory() as tmp:
        inner = "data.json" if portable else "db.sqlite3"
        snap = Path(tmp) / inner
        if portable:
            tables, rows = _dump_json(snap)
        else:
            _snapshot_to(snap)
            tables, rows = check_db_file(snap)
        part = out_dir / (final.name + ".part")
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap, inner)
            media_files = 0
            media_root = Path(settings.MEDIA_ROOT)
            from . import cloud
            if include_media and cloud.active():
                include_media = False               # the pictures live in the cloud bucket, not on this disk
            if include_media and media_root.is_dir():
                for f in sorted(media_root.rglob("*")):
                    if f.is_file():
                        z.write(f, "media/" + f.relative_to(media_root).as_posix())
                        media_files += 1
            z.writestr("info.txt", f"Topside backup ({'portable JSON' if portable else 'SQLite'})\nmade: {now:%Y-%m-%d %H:%M:%S}\ntables: {tables}\nrows: {rows}\nmedia files: {media_files}\n")
        part.replace(final)
    # prove the finished zip reads back
    verify_zip(final)
    res = Result(final, final.stat().st_size, tables, rows)
    extra = extra_dir()
    if extra:
        try:
            extra.mkdir(parents=True, exist_ok=True)
            shutil.copy2(final, extra / final.name)
        except OSError as e:
            res.warnings.append(f"Could not copy to the second location ({extra}): {e}")
    from . import offsite
    if offsite.active():                                  # the private bucket is on: keep a copy there too
        try:
            offsite.upload(final)
        except Exception as e:                            # never fail the backup over this
            from . import cloud
            res.warnings.append("The backup is saved on the server, but the copy to the cloud bucket failed: " + cloud._plain_error(e))
    if prune and prefix == AUTO:
        res.pruned = prune_old(now)
    return res


def verify_zip(path):
    try:
        with zipfile.ZipFile(path) as z:
            if z.testzip() is not None:
                raise BackupError("The backup file is damaged.")
            if not {"db.sqlite3", "data.json"} & set(z.namelist()):
                raise BackupError("That zip has no database in it.")
    except zipfile.BadZipFile:
        raise BackupError("That is not a valid backup zip.")


# ---- listing ---------------------------------------------------------------
def list_backups():
    """Newest first: [{name, size, when, kind}]"""
    out = []
    d = backup_dir(create=False)
    if not d.is_dir():
        return out
    for f in d.iterdir():
        m = NAME_RE.match(f.name)
        if m and f.is_file():
            out.append({"name": f.name, "size": f.stat().st_size, "when": name_time(f.name),
                        "kind": "safety" if m.group(1) == SAFETY else "auto"})
    return sorted(out, key=lambda b: b["when"], reverse=True)


def last_backup():
    for b in list_backups():
        if b["kind"] == "auto":
            return b
    return None


def table_sizes(limit=8):
    """(total records, [(plain name, count), ...] biggest first) for what a backup holds, so a large backup can be explained."""
    from django.apps import apps
    skip = {m.lower() for m in JSON_EXCLUDE}
    rows = []
    for model in apps.get_models():
        label = model._meta.label_lower
        if label in skip or model._meta.app_label in skip or model._meta.app_label in ("sessions", "contenttypes"):
            continue
        rows.append((str(model._meta.verbose_name_plural).capitalize(), model.objects.count()))
    rows.sort(key=lambda r: -r[1])
    return sum(n for _, n in rows), [r for r in rows if r[1]][:limit]


def status(now=None):
    """('none'|'stale'|'ok', last backup dict or None)"""
    now = now or datetime.now()
    last = last_backup()
    if not last:
        return "none", None
    if now - last["when"] > timedelta(hours=STALE_HOURS):
        return "stale", last
    return "ok", last


def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


# ---- thinning out ----------------------------------------------------------
def plan_prune(items, now):
    """
    items: [(name, datetime)] of automatic backups. Returns the set of names to delete.
    Keep all < 14 days; the newest per ISO week up to 60 days; the newest per month up to a year.
    The newest backup is never deleted.
    """
    items = sorted(items, key=lambda i: i[1], reverse=True)
    keep, seen = set(), set()
    for i, (name, when) in enumerate(items):
        age = now - when
        if age <= timedelta(days=KEEP_ALL_DAYS):
            bucket = None
        elif age <= timedelta(days=KEEP_WEEKLY_DAYS):
            bucket = ("w",) + tuple(when.isocalendar()[:2])
        elif age <= timedelta(days=KEEP_MONTHLY_DAYS):
            bucket = ("m", when.year, when.month)
        else:
            bucket = "expired"
        if bucket is None or i == 0:
            keep.add(name)
            seen.add(bucket)
        elif bucket != "expired" and bucket not in seen:
            keep.add(name)
            seen.add(bucket)
    return {n for n, _ in items} - keep


def prune_old(now=None):
    now = now or datetime.now()
    d = backup_dir(create=False)
    autos = [(b["name"], b["when"]) for b in list_backups() if b["kind"] == "auto"]
    safeties = [b["name"] for b in list_backups() if b["kind"] == "safety"][KEEP_SAFETY:]
    doomed = sorted(plan_prune(autos, now)) + safeties
    extra = extra_dir()
    for n in doomed:
        for base in (d, extra):
            if base and (base / n).exists():
                try:
                    (base / n).unlink()
                except OSError:
                    pass
    from . import offsite
    if offsite.active() and doomed:
        try:
            offsite.delete(doomed)
        except Exception:
            pass
    return doomed


# ---- restoring -------------------------------------------------------------
def restore_backup(path, now=None):
    """Replace everything with the contents of the backup zip. Returns the safety backup Result."""
    path = Path(path)
    if not path.is_file():
        raise BackupError(f"No such file: {path}")
    verify_zip(path)
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
    portable = "data.json" in names
    if not portable and not is_sqlite():
        raise BackupError("That backup is an SQLite file copy, which can't be loaded into this database. "
                          "Make a portable one first: manage.py backup_db --portable (on the old setup).")
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(path) as z:
            z.extract("data.json" if portable else "db.sqlite3", tmp)
        snap = Path(tmp) / ("data.json" if portable else "db.sqlite3")
        if portable:
            try:
                _scan_json(snap)
            except ValueError:
                raise BackupError("The data inside that backup is not readable.")
        else:
            tables, rows = check_db_file(snap)
            if tables == 0:
                raise BackupError("That backup has no tables in it.")
        safety = make_backup(prefix=SAFETY, now=now, prune=False)
        prune_old(now)
        if portable:
            try:
                _load_json(snap)
            except Exception as e:                   # all-or-nothing: the old data is still there
                raise BackupError(f"Could not load that backup (nothing was changed): {e}")
        else:
            src = sqlite3.connect(str(snap))
            try:
                if _in_memory():
                    connection.ensure_connection()
                    src.backup(connection.connection)
                else:
                    connection.close()               # let go of the file, then copy over it
                    dest = sqlite3.connect(str(connection.settings_dict["NAME"]), timeout=30)
                    try:
                        src.backup(dest)
                    finally:
                        dest.close()
            finally:
                src.close()
    _restore_media(path)
    return safety


def _restore_media(path):
    from django.utils._os import safe_join
    root = settings.MEDIA_ROOT
    with zipfile.ZipFile(path) as z:
        for n in z.namelist():
            if n.startswith("media/") and not n.endswith("/"):
                try:
                    dest = Path(safe_join(root, n[len("media/"):]))
                except Exception:
                    continue                          # a path that tries to leave the media folder is skipped
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(z.read(n))


# ---- automatic daily backup when there is no Windows Task Scheduler (on the web host) ----------
import threading

_auto_lock = threading.Lock()
AUTO_EVERY_HOURS = 24
AUTO_CLAIM = ".auto-backup-running"
AUTO_CLAIM_STALE = timedelta(hours=3)                 # a claim left by a worker that was stopped mid-backup


def _claim_auto(now):
    """r383: the live site runs two web workers (separate processes), and each could start the daily backup at the same moment.
    The first to create this file in the backups folder makes it; the other sees it and does nothing. -> True when claimed."""
    import os
    path = backup_dir() / AUTO_CLAIM
    for _try in range(2):
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            try:
                if datetime.now() - datetime.fromtimestamp(path.stat().st_mtime) < AUTO_CLAIM_STALE:
                    return False
                path.unlink()
            except OSError:
                return False
    return False


def _release_auto():
    try:
        (backup_dir() / AUTO_CLAIM).unlink()
    except OSError:
        pass


def auto_backup_enabled():
    return bool(getattr(settings, "CRM_AUTO_BACKUP", False))


def auto_backup_if_due(now=None, background=True):
    """
    Called when someone opens the dashboard or My day. If the last backup is over a day old,
    make one (in the background so nobody waits). Returns True if one was started.
    """
    if not auto_backup_enabled():
        return False
    now = now or datetime.now()
    last = last_backup()
    if last and now - last["when"] < timedelta(hours=AUTO_EVERY_HOURS):
        return False
    if not _auto_lock.acquire(blocking=False):
        return False                                  # one is already running in this worker
    if not _claim_auto(now):
        _auto_lock.release()
        return False                                  # ... or in the other one

    def work():
        try:
            make_backup(now=now)
        except Exception:
            pass                                      # the Backups page / dashboard warning will show it is overdue
        finally:
            from django.db import connections
            connections.close_all()
            _release_auto()
            _auto_lock.release()

    if background:
        threading.Thread(target=work, daemon=True).start()
    else:
        work()
    return True
