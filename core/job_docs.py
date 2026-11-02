"""Job documents (r267): contracts, permits, receipts and other files on a job's page, added by dragging them in.

They are JobFile rows whose kind is not photo or video (pictures keep their own page). Nothing here changes how photos work.
"""
import os

from django.utils import timezone

from . import photos
from .models import JobFile

MAX_BYTES = 25 * 1024 * 1024
# Only ordinary office and picture files. Anything that can run or carry a script (html, svg, js, exe...) is refused.
ALLOWED = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".txt", ".rtf", ".ppt", ".pptx", ".odt", ".ods", ".zip",
           ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".msg", ".eml"}
KINDS = [(k, label) for k, label in JobFile.Kind.choices if k not in ("photo", "video")]
_HINTS = (("permit", JobFile.Kind.PERMIT), ("contract", JobFile.Kind.CONTRACT), ("agreement", JobFile.Kind.CONTRACT), ("signed", JobFile.Kind.CONTRACT),
          ("receipt", JobFile.Kind.RECEIPT), ("invoice", JobFile.Kind.RECEIPT), ("report", JobFile.Kind.REPORT), ("inspection", JobFile.Kind.REPORT), ("measure", JobFile.Kind.REPORT))


class DocError(Exception):
    pass


def can_view(user):
    return user.has_perm("core.view_jobfile") or user.has_perm("core.change_jobfile")


def can_add(user, job):
    return user.has_perm("core.add_jobfile")


def guess_kind(name):
    low = (name or "").lower()
    for word, kind in _HINTS:
        if word in low:
            return kind
    return JobFile.Kind.OTHER


def for_job(job):
    return JobFile.objects.filter(job=job).exclude(kind__in=("photo", "video")).select_related("uploaded_by").order_by("-created_at", "-pk")


def label(f):
    return f.caption or os.path.basename(f.file.name)


def save(job, user, upload, kind="", now=None):
    name = os.path.basename(getattr(upload, "name", "") or "").strip()
    ext = os.path.splitext(name)[1].lower()
    if not name or ext not in ALLOWED:
        raise DocError(f"{name or 'That file'} can't be added here (allowed: PDF, Word, Excel, text, pictures, zip).")
    if upload.size > MAX_BYTES:
        raise DocError(f"{name} is too large (over {MAX_BYTES // (1024 * 1024)} MB).")
    if upload.size == 0:
        raise DocError(f"{name} is empty.")
    valid = {k for k, _ in KINDS}
    kind = kind if kind in valid else guess_kind(name)
    f = JobFile(job=job, uploaded_by=user if getattr(user, "pk", None) else None, kind=kind, caption=name[:300], taken_at=now or timezone.now())
    f.file.save(name, upload, save=False)
    f.save()
    return f


def card(user, job):
    if not can_view(user):
        return {"docs": None}
    rows = [{"file": f, "name": label(f), "url": f.file.url, "can_delete": photos.can_delete(user, f)} for f in for_job(job)]
    return {"docs": {"rows": rows, "can_add": can_add(user, job), "kinds": KINDS, "max_mb": MAX_BYTES // (1024 * 1024),
                     "accept": ",".join(sorted(ALLOWED))}}
