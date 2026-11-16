"""
Housecall Pro files: copy the photos and documents attached to jobs in Housecall Pro onto the matching jobs in Topside (r324).

How it works (found with `manage.py hcp_probe`):
  * A job's files come with `GET /jobs/<id>?expand[]=attachments`: a list of {id, file_name, url, file_type}. Customers carry none; files hang off jobs.
  * `url` is a short-lived Amazon link. It is fetched right after the job is read, WITHOUT the Housecall Pro key (sending the key makes Amazon refuse it), and never stored.
  * Only jobs already in Topside (they carry the Housecall Pro job ID) are looked at: every open job, plus finished jobs from the last few years.
  * Safe to stop and run again: each saved file keeps its Housecall Pro attachment ID (JobFile.hcp_attachment_id) and is skipped next time.
  * Pictures go through the same shrink-and-thumbnail step as photos taken in the app; videos are skipped (counted, not saved); anything over 30 MB is skipped.
  * It refuses to save files unless Cloudflare R2 is switched on, because the web host's disk is small.
The API key is read from the HCP_API_KEY environment setting on the host. It is never stored, logged or shown.
"""
import io
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.core.files.base import ContentFile
from django.db.models import Q
from django.utils import timezone
from django.utils.text import get_valid_filename

from . import photos
from .models import HcpFileImport, Job, JobFile

log = logging.getLogger(__name__)

API = "https://api.housecallpro.com"
STALE_SECONDS = 180
MAX_FILE_BYTES = photos.MAX_UPLOAD_BYTES
PICTURE_EXT = {"jpg", "jpeg", "png", "webp"}
VIDEO_EXT = {"mp4", "mov", "m4v", "avi", "mkv", "wmv", "3gp", "webm"}
KIND_WORDS = (("contract", JobFile.Kind.CONTRACT), ("permit", JobFile.Kind.PERMIT), ("receipt", JobFile.Kind.RECEIPT), ("report", JobFile.Kind.REPORT))


class HcpFilesError(Exception):
    """Something that stops the whole run (wrong key, no storage)."""


class TooBig(Exception):
    pass


# ---- talking to Housecall Pro and Amazon (module-level so tests can replace them) -------------------------------------------------------------
def api_key():
    return os.environ.get("HCP_API_KEY", "").strip()


def api_get(path):
    """GET one Housecall Pro API address -> parsed JSON. Waits and tries again when told to slow down."""
    key = api_key()
    if not key:
        raise HcpFilesError("HCP_API_KEY is not set on the host (Render > Environment).")
    for attempt in range(4):
        req = urllib.request.Request(API + path, headers={"Authorization": f"Token {key}", "Accept": "application/json", "User-Agent": "Topside"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8", "replace") or "null")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise HcpFilesError("Housecall Pro refused the API key (check HCP_API_KEY).")
            if e.code == 429 and attempt < 3:
                time.sleep(min(30, int(e.headers.get("Retry-After", "5") or 5)))
                continue
            if e.code == 404:
                return None
            raise


def download(url):
    """GET a file's link (no key) -> bytes. Raises TooBig past the size limit."""
    req = urllib.request.Request(url, headers={"User-Agent": "Topside"})
    with urllib.request.urlopen(req, timeout=120) as r:
        size = int(r.headers.get("Content-Length", "0") or 0)
        if size > MAX_FILE_BYTES:
            raise TooBig
        data = r.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise TooBig
    return data


# ---- which jobs ------------------------------------------------------------------------------------------------------------------------------
def eligible_jobs(years=2, today=None):
    """-> (job ids in the order they are done, open count, finished count). Every open job, then finished ones from the last `years` years, newest first.
    A job is finished when it is in the Paid stage (where the importer puts finished jobs)."""
    today = today or timezone.localdate()
    cutoff = today - timedelta(days=365 * int(years))
    jobs = Job.objects.exclude(hcp_id="")
    open_ids = list(jobs.exclude(stage__key="paid").order_by("-pk").values_list("pk", flat=True))
    recent = Q(completed_at__gte=cutoff) | Q(completed_at__isnull=True, sold_at__gte=cutoff) | Q(completed_at__isnull=True, sold_at__isnull=True, created_at__date__gte=cutoff)
    done_ids = list(jobs.filter(stage__key="paid").filter(recent).order_by("-pk").values_list("pk", flat=True))
    return open_ids + done_ids, len(open_ids), len(done_ids)


# ---- one job ----------------------------------------------------------------------------------------------------------------------------------
def classify(file_name, file_type=""):
    ext = (file_name or "").rsplit(".", 1)[-1].lower() if "." in (file_name or "") else ""
    ftype = (file_type or "").lower()
    if ext in VIDEO_EXT or ftype.startswith("video"):
        return "video"
    if ext in PICTURE_EXT or (not ext and ftype in ("image/jpeg", "image/png", "image/webp")):
        return "photo"
    return "other"


def kind_for(file_name):
    low = (file_name or "").lower()
    return next((k for word, k in KIND_WORDS if word in low), JobFile.Kind.OTHER)


def save_file(job, att_id, name, data, kind):
    """Store one downloaded file on the job. A picture is shrunk like any photo; one that cannot be read as a picture is kept as it is."""
    safe = get_valid_filename(name or "file")[:80] or "file"
    if kind == "photo":
        try:
            main, thumb = photos.process_image(io.BytesIO(data))
        except photos.PhotoError:
            kind = "other"
        else:
            stored = uuid.uuid4().hex + ".jpg"
            jf = JobFile(job=job, kind=JobFile.Kind.PHOTO, caption=(name or "")[:300], hcp_attachment_id=att_id)
            jf.file.save(stored, ContentFile(main), save=False)
            jf.thumb.save(stored, ContentFile(thumb), save=False)
            jf.save()
            return len(main)
    jf = JobFile(job=job, kind=kind_for(name), caption=(name or "")[:300], hcp_attachment_id=att_id)
    jf.file.save(f"{uuid.uuid4().hex[:8]}_{safe}", ContentFile(data), save=False)
    jf.save()
    return len(data)


def do_job(job, dry, tally):
    """Read one job's attachment list and save what is not here yet. Counts into `tally`."""
    data = api_get(f"/jobs/{job.hcp_id}?expand[]=attachments") or {}
    atts = data.get("attachments") or []
    if not atts:
        return
    tally["jobs_with_files"] += 1
    have = set(job.files.exclude(hcp_attachment_id="").values_list("hcp_attachment_id", flat=True))
    for a in atts:
        att_id, name, url = str(a.get("id") or ""), a.get("file_name") or "file", a.get("url") or ""
        kind = classify(name, a.get("file_type", ""))
        tally["files_seen"] += 1
        if not att_id or not url:
            tally["no_link"] += 1
        elif att_id in have:
            tally["already_here"] += 1
        elif kind == "video":
            tally["videos_skipped"] += 1
        elif dry:
            tally["would_save"] += 1
        else:
            try:
                blob = download(url)
            except TooBig:
                tally["too_big"] += 1
                continue
            except Exception as exc:                       # one file that will not come must not stop the rest
                log.warning("HCP files: a file could not be downloaded (%s)", type(exc).__name__)
                tally["failed"] += 1
                continue
            tally["saved_bytes"] += save_file(job, att_id, name, blob, kind)
            tally["saved"] += 1
            have.add(att_id)


# ---- the run ----------------------------------------------------------------------------------------------------------------------------------
def storage_ready():
    return bool(getattr(settings, "USE_R2", False) or getattr(settings, "HCP_FILES_ALLOW_DISK", False))


def is_running(imp):
    return imp.status == HcpFileImport.Status.RUNNING and imp.heartbeat and (timezone.now() - imp.heartbeat).total_seconds() < STALE_SECONDS


def create(user, years, dry):
    ids, n_open, n_done = eligible_jobs(years)
    return HcpFileImport.objects.create(created_by=user, years=int(years), dry_run=bool(dry), job_ids=ids, total_jobs=len(ids), result={"open_jobs": n_open, "finished_jobs": n_done})


def start(import_id):
    """Start or continue. Returns an error message, or '' when it started."""
    imp = HcpFileImport.objects.filter(pk=import_id).first()
    if imp is None:
        return "That run no longer exists."
    if is_running(imp):
        return ""
    if HcpFileImport.objects.filter(status=HcpFileImport.Status.RUNNING, heartbeat__gte=timezone.now() - timedelta(seconds=STALE_SECONDS)).exclude(pk=imp.pk).exists():
        return "Another file import is still running."
    if imp.status == HcpFileImport.Status.DONE:
        return "That run has finished."
    if not api_key():
        return "HCP_API_KEY is not set on the host. Add it in Render > Environment (your Housecall Pro API key), then try again."
    if not imp.dry_run and not storage_ready():
        return "Cloudflare R2 is not switched on, and the web host's disk is too small for these files. Set the four R2 settings in Render first."
    HcpFileImport.objects.filter(pk=imp.pk).update(status=HcpFileImport.Status.RUNNING, heartbeat=timezone.now(), message="Starting...")
    if getattr(settings, "HCP_IMPORT_SYNC", False):
        run(imp.pk)
    else:
        threading.Thread(target=_thread, args=(imp.pk,), daemon=True, name=f"hcp-files-{imp.pk}").start()
    return ""


def stop(import_id):
    HcpFileImport.objects.filter(pk=import_id, status=HcpFileImport.Status.RUNNING).update(status=HcpFileImport.Status.STOPPED, message="Stopped. Continue picks up where it left off.")


def _thread(import_id):
    from django.db import close_old_connections
    try:
        run(import_id)
    finally:
        close_old_connections()


def run(import_id):
    imp = HcpFileImport.objects.get(pk=import_id)
    tally = Counter({k: v for k, v in imp.result.items() if isinstance(v, int) and k not in ("open_jobs", "finished_jobs")})
    extra = {k: imp.result[k] for k in ("open_jobs", "finished_jobs") if k in imp.result}
    pause = getattr(settings, "HCP_FILES_PAUSE", 0.3)
    try:
        for i in range(imp.done_jobs, len(imp.job_ids)):
            if HcpFileImport.objects.filter(pk=imp.pk).values_list("status", flat=True).first() != HcpFileImport.Status.RUNNING:
                return                                          # stopped by hand
            job = Job.objects.filter(pk=imp.job_ids[i]).first()
            if job is not None and job.hcp_id:
                try:
                    do_job(job, imp.dry_run, tally)
                except HcpFilesError:
                    raise
                except Exception as exc:                        # this job cannot be read: note it, go on
                    log.warning("HCP files: job %s could not be read (%s)", job.pk, type(exc).__name__)
                    tally["jobs_failed"] += 1
            HcpFileImport.objects.filter(pk=imp.pk).update(done_jobs=i + 1, heartbeat=timezone.now(), result={**extra, **dict(tally)},
                                                           message=f"{i + 1:,} of {len(imp.job_ids):,} jobs looked at")
            if pause:
                time.sleep(pause)
        HcpFileImport.objects.filter(pk=imp.pk).update(status=HcpFileImport.Status.DONE, heartbeat=timezone.now(), result={**extra, **dict(tally)}, message="Finished.")
    except Exception as exc:  # noqa: BLE001 - shown to the person, who can press Continue
        text = str(exc)[:240] if isinstance(exc, HcpFilesError) else f"{type(exc).__name__}"
        HcpFileImport.objects.filter(pk=imp.pk).update(status=HcpFileImport.Status.FAILED, message=f"Stopped: {text}", heartbeat=timezone.now(), result={**extra, **dict(tally)})
