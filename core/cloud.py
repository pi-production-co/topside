"""
Cloud storage helpers: is the R2 bucket in use, does it work, and copy the files that were saved on the
server's own disk before it was switched on.
"""
import time
import uuid
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile, File
from django.core.files.storage import storages


def storage():
    return storages["default"]


def active():
    """True when uploads go to the cloud bucket."""
    return hasattr(storage(), "signed_url")


def half_configured():
    """Some of the four R2 settings are filled in but not all of them (so files are still going to the disk)."""
    missing = list(getattr(settings, "R2_MISSING", []))
    return missing if 0 < len(missing) < 4 else []


def bucket_name():
    return getattr(settings, "R2_BUCKET", "") or ""


def media_root():
    return Path(settings.MEDIA_ROOT)


def local_names():
    """Every file saved on the server's disk, as a storage name like 'job_files/ab12.jpg'."""
    root = media_root()
    if not root.is_dir():
        return []
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def remote_sizes():
    """{name: size} for everything in the bucket (a listing, not one request per file)."""
    st = storage()
    bucket = getattr(st, "bucket", None)
    if bucket is not None:
        return {o.key: o.size for o in bucket.objects.all() if not o.key.endswith("/")}
    out = {}                                                   # any other storage: walk it
    stack = [""]
    while stack:
        base = stack.pop()
        try:
            dirs, files = st.listdir(base)
        except FileNotFoundError:                              # no uploads yet: the folder does not exist
            continue
        stack.extend(f"{base}/{d}".lstrip("/") for d in dirs)
        for f in files:
            n = f"{base}/{f}".lstrip("/")
            out[n] = st.size(n)
    return out


def test_connection():
    """Write, read back and delete a tiny file. Returns (ok, message in plain words)."""
    if not active():
        return False, "Cloud storage is not switched on (the R2 settings are missing), so files are saved on the server's disk."
    st = storage()
    name = f"_checks/{uuid.uuid4().hex}.txt"
    payload = b"topside connection check"
    saved = None
    try:
        saved = st.save(name, ContentFile(payload))
        with st.open(saved, "rb") as f:
            back = f.read()
        if back != payload:
            return False, "The bucket accepted a test file but gave back something different."
        return True, f"Connected. A test file was saved to the bucket “{bucket_name()}”, read back and removed."
    except Exception as exc:                                    # network, wrong key, wrong bucket name ...
        return False, "Could not use the bucket: " + _plain_error(exc)
    finally:
        if saved:
            try:
                st.delete(saved)
            except Exception:
                pass


def _plain_error(exc):
    text = str(exc)
    low = text.lower()
    if "nosuchbucket" in low or "specified bucket does not exist" in low:
        return "the bucket name was not found. Check R2_BUCKET spelling."
    if "invalidaccesskeyid" in low or "signaturedoesnotmatch" in low or "403" in low or "accessdenied" in low:
        return "Cloudflare refused the keys. Check R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY, and that the token has Object Read & Write on this bucket."
    if "could not connect" in low or "name or service not known" in low or "endpoint" in low:
        return "could not reach Cloudflare. Check R2_ACCOUNT_ID."
    return text[:300] or exc.__class__.__name__


def pending():
    """Local files that are not in the bucket yet (or are there with a different size). Returns [(name, size)]."""
    if not active():
        return []
    remote = remote_sizes()
    root = media_root()
    out = []
    for n in local_names():
        size = (root / n).stat().st_size
        if remote.get(n) != size:
            out.append((n, size))
    return out


def copy_to_cloud(budget_seconds=None, now=time.monotonic):
    """
    Copy files saved on the server's disk into the bucket. Nothing is deleted. With `budget_seconds` it
    stops when the time is up so a web request never runs too long; run it again to continue.
    Returns {"copied": n, "failed": [(name, why)], "remaining": n, "bytes": n}.
    """
    if not active():
        raise RuntimeError("Cloud storage is not switched on.")
    st = storage()
    root = media_root()
    todo = pending()
    started = now()
    copied = moved = 0
    failed = []
    for n, size in todo:
        if budget_seconds is not None and now() - started > budget_seconds:
            break
        try:
            if st.exists(n):                                    # a half-uploaded or different file: replace it
                st.delete(n)
            with open(root / n, "rb") as fh:
                got = st.save(n, File(fh))
            if got != n:
                st.delete(got)
                raise RuntimeError("the bucket stored it under a different name")
            copied += 1
            moved += size
        except Exception as exc:
            failed.append((n, _plain_error(exc)))
    return {"copied": copied, "failed": failed, "remaining": len(todo) - copied - len(failed), "bytes": moved}


def remove_copied_local():
    """Delete disk copies that are safely in the bucket (same name and size). Returns how many were removed."""
    if not active():
        raise RuntimeError("Cloud storage is not switched on.")
    remote = remote_sizes()
    root = media_root()
    removed = 0
    for n in local_names():
        p = root / n
        if remote.get(n) == p.stat().st_size:
            p.unlink()
            removed += 1
    for d in sorted((x for x in root.rglob("*") if x.is_dir()), key=lambda x: len(x.parts), reverse=True):
        try:
            d.rmdir()                                           # only succeeds on empty folders
        except OSError:
            pass
    return removed
