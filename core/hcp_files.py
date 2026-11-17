"""
Housecall Pro files: copy the photos and documents attached to jobs in Housecall Pro onto the matching jobs in Topside (r324, matching fixed in r325).

How it works (found with `manage.py hcp_probe`):
  * `GET /jobs?page=N&page_size=100&expand[]=attachments` lists Housecall Pro's jobs, each with its `invoice_number` and a list of attachments {id, file_name, url, file_type}.
    Customers carry none; files hang off jobs.
  * Topside keeps the "Job #" from the export as a job's Housecall Pro ID (e.g. "18-1", or "18-1~20240105" when a number was used twice), NOT the API's internal job ID.
    So a Housecall Pro job is matched to a Topside job by that number: the exact ID first, otherwise the number before any "~" when only one Topside job has it.
  * `url` is a short-lived Amazon link. It is fetched without the Housecall Pro key (sending the key makes Amazon refuse it), is never stored, and is asked for again once if it has expired.
  * Only jobs already in Topside are wanted: every open job, plus finished jobs from the last few years. Everything else in Housecall Pro's list is passed over.
  * Safe to stop and run again: each saved file keeps its Housecall Pro attachment ID (JobFile.hcp_attachment_id) and is skipped next time; a run continues from the page it reached.
  * Pictures go through the same shrink-and-thumbnail step as photos taken in the app; anything over 30 MB is skipped.
  * Videos (r339) are skipped and counted unless the run asks for them. A count-only run that asks for them adds up how many there are and how big (it reads each link's size, it downloads
    nothing). A real run copies each video one at a time, streamed through a temporary file so a big clip never sits in memory, up to the run's size limit (100 MB by default); a bigger
    one, or one that is not an MP4/MOV/WEBM, is skipped and counted. A video has no preview picture (there is nothing here to make one).
  * It refuses to save files unless Cloudflare R2 is switched on, because the web host's disk is small.
The API key is read from the HCP_API_KEY environment setting on the host. It is never stored, logged or shown.
"""
import gc
import io
import json
import logging
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.conf import settings
from django.core.files.base import ContentFile, File
from django.db.models import Q
from django.utils import timezone
from django.utils.text import get_valid_filename

from . import photos
from .models import HcpFileImport, Job, JobFile

log = logging.getLogger(__name__)

API = "https://api.housecallpro.com"
PAGE_SIZE = 100
STALE_SECONDS = 180
MAX_FILE_BYTES = photos.MAX_UPLOAD_BYTES
WORKERS = 3                          # files fetched, shrunk and stored at the same time (HCP_FILES_WORKERS in the host's environment overrides it); the database is never touched by these
BIG_PICTURE_PIXELS = 50_000_000      # a picture this large that is not a JPEG cannot be decoded at reduced size, so on a small host it is kept as it came instead of being shrunk
PICTURE_EXT = {"jpg", "jpeg", "png", "webp"}
VIDEO_EXT = {"mp4", "mov", "m4v", "avi", "mkv", "wmv", "3gp", "webm"}
KIND_WORDS = (("contract", JobFile.Kind.CONTRACT), ("permit", JobFile.Kind.PERMIT), ("receipt", JobFile.Kind.RECEIPT), ("report", JobFile.Kind.REPORT))
NOT_COUNTS = ("open_jobs", "finished_jobs", "hcp_shape", "topside_shape")


class HcpFilesError(Exception):
    """Something that stops the whole run (wrong key, no storage)."""


class TooBig(Exception):
    pass


class StopRun(Exception):
    """Stop was pressed while a page was being worked through."""


# ---- talking to Housecall Pro and Amazon (module-level so tests can replace them) -------------------------------------------------------------
def api_key():
    return os.environ.get("HCP_API_KEY", "").strip()


def api_get(path):
    """GET one Housecall Pro API address -> parsed JSON (None when it does not exist). Waits and tries again when told to slow down."""
    key = api_key()
    if not key:
        raise HcpFilesError("HCP_API_KEY is not set on the host (Render > Environment).")
    for attempt in range(4):
        req = urllib.request.Request(API + path, headers={"Authorization": f"Token {key}", "Accept": "application/json", "User-Agent": "Topside"})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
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


def download_video(url, cap):
    """GET a video's link (no key), streamed into a temporary file -> the open file, rewound. Raises TooBig past `cap` bytes. The caller closes it (which deletes it)."""
    req = urllib.request.Request(url, headers={"User-Agent": "Topside"})
    out = tempfile.TemporaryFile()
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            if int(r.headers.get("Content-Length", "0") or 0) > cap:
                raise TooBig
            total = 0
            while True:
                chunk = r.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > cap:
                    raise TooBig
                out.write(chunk)
        out.seek(0)
        return out
    except BaseException:
        out.close()
        raise


def video_size(url):
    """How big the file behind a link is, in bytes, without downloading it (asks for the first byte only: the links are signed for GET, so a HEAD would be refused). None when it cannot be told."""
    req = urllib.request.Request(url, headers={"User-Agent": "Topside", "Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        rng = r.headers.get("Content-Range", "")
        if "/" in rng and rng.rsplit("/", 1)[1].strip().isdigit():
            return int(rng.rsplit("/", 1)[1])
        size = int(r.headers.get("Content-Length", "0") or 0)
        return size or None


# ---- which jobs ------------------------------------------------------------------------------------------------------------------------------
def eligible_jobs(years=2, today=None):
    """-> (Topside job ids, open count, finished count). Every open job, then finished ones from the last `years` years, newest first.
    A job is finished when it is in the Paid stage (where the importer puts finished jobs)."""
    today = today or timezone.localdate()
    cutoff = today - timedelta(days=365 * int(years))
    jobs = Job.objects.exclude(hcp_id="")
    open_ids = list(jobs.exclude(stage__key="paid").order_by("-pk").values_list("pk", flat=True))
    recent = Q(completed_at__gte=cutoff) | Q(completed_at__isnull=True, sold_at__gte=cutoff) | Q(completed_at__isnull=True, sold_at__isnull=True, created_at__date__gte=cutoff)
    done_ids = list(jobs.filter(stage__key="paid").filter(recent).order_by("-pk").values_list("pk", flat=True))
    return open_ids + done_ids, len(open_ids), len(done_ids)


class Matcher:
    """Finds the Topside job for a Housecall Pro job number."""

    def __init__(self, job_ids):
        self.by_id, self.by_base = {}, {}
        for pk, hid in Job.objects.filter(pk__in=job_ids).exclude(hcp_id="").values_list("pk", "hcp_id"):
            self.by_id[hid] = pk
            self.by_base.setdefault(hid.split("~")[0], []).append(pk)

    def find(self, number):
        """-> (job pk or None, 'ambiguous' when several Topside jobs share the number and none is exact)."""
        number = (number or "").strip()
        if not number:
            return None, ""
        if number in self.by_id:
            return self.by_id[number], ""
        pks = self.by_base.get(number, [])
        if len(pks) == 1:
            return pks[0], ""
        return None, "ambiguous" if pks else ""


def shape(text):
    """A number's look without its digits: 18-1 -> 99-9, J00042 -> A99999. For telling whether two numbering styles agree."""
    return re.sub(r"[A-Za-z]", "A", re.sub(r"\d", "9", str(text or "")))[:20]


# ---- one job's files --------------------------------------------------------------------------------------------------------------------------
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


def _too_big_to_shrink(data):
    """True for a very large picture that cannot be opened cheaply (anything but a JPEG, which is decoded at reduced size)."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as im:
            return im.format not in ("JPEG", "MPO") and im.width * im.height > BIG_PICTURE_PIXELS
    except Exception:                                   # not a picture Pillow can read: process_image will say so
        return False


def _put(field_name, name, data):
    """Save bytes into the file storage under the field's usual folder. Touches no database, so it is safe in a worker thread."""
    field = JobFile._meta.get_field(field_name)
    return field.storage.save(field.generate_filename(None, name), ContentFile(data))


def _fresh_url(api_id, att_id):
    """The link in the list has expired: ask Housecall Pro for this job's files again and take this file's new link."""
    data = api_get(f"/jobs/{api_id}?expand[]=attachments") or {}
    return next((a.get("url") for a in data.get("attachments") or [] if str(a.get("id")) == att_id), "")


def fetch_and_store(api_id, att_id, name, url, kind):
    """One file from start to finish WITHOUT touching the database, so several can run at once: download, shrink a picture, put it in storage.
    -> {"outcome": "saved" | "too_big" | "failed", "kind", "file", "thumb", "bytes"}"""
    try:
        try:
            blob = download(url)
        except urllib.error.HTTPError as e:
            if e.code not in (400, 401, 403):
                raise
            fresh = _fresh_url(api_id, att_id)                       # the link ran out of time: one new one, then give up on this file
            if not fresh:
                raise
            blob = download(fresh)
    except TooBig:
        return {"outcome": "too_big"}
    except Exception as exc:                                          # one file that will not come must not stop the rest
        log.warning("HCP files: a file could not be downloaded (%s)", type(exc).__name__)
        return {"outcome": "failed"}
    try:
        if kind == "photo" and _too_big_to_shrink(blob):
            kind = "other"
        if kind == "photo":
            try:
                main, thumb = photos.process_image(io.BytesIO(blob))
            except photos.PhotoError:
                kind = "other"                                        # not readable as a picture: keep it as it came
            else:
                stored = uuid.uuid4().hex + ".jpg"
                return {"outcome": "saved", "kind": JobFile.Kind.PHOTO, "file": _put("file", stored, main), "thumb": _put("thumb", stored, thumb), "bytes": len(main)}
        safe = get_valid_filename(name or "file")[:80] or "file"
        return {"outcome": "saved", "kind": kind_for(name), "file": _put("file", f"{uuid.uuid4().hex[:8]}_{safe}", blob), "thumb": "", "bytes": len(blob)}
    except Exception as exc:
        log.warning("HCP files: a file could not be stored (%s)", type(exc).__name__)
        return {"outcome": "failed"}
    finally:
        del blob


def _with_fresh_link(api_id, att_id, url, fn):
    """fn(url); when the link has run out of time, once more with a new one from Housecall Pro."""
    try:
        return fn(url)
    except urllib.error.HTTPError as e:
        if e.code not in (400, 401, 403):
            raise
        fresh = _fresh_url(api_id, att_id)
        if not fresh:
            raise
        return fn(fresh)


def fetch_video(api_id, att_id, name, url, cap):
    """One video from start to finish WITHOUT touching the database: streamed to a temporary file, checked to be a video the app can play, put in storage.
    -> {"outcome": "saved" | "too_big" | "format" | "failed", "file", "bytes"}"""
    try:
        fh = _with_fresh_link(api_id, att_id, url, lambda u: download_video(u, cap))
    except TooBig:
        return {"outcome": "too_big"}
    except Exception as exc:                                          # one video that will not come must not stop the rest
        log.warning("HCP files: a video could not be downloaded (%s)", type(exc).__name__)
        return {"outcome": "failed"}
    try:
        ext = photos.video_kind(fh.read(16))
        if not ext:
            return {"outcome": "format"}
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(0)
        field = JobFile._meta.get_field("file")
        stored = field.storage.save(field.generate_filename(None, uuid.uuid4().hex + ext), File(fh))
        return {"outcome": "saved", "file": stored, "bytes": size}
    except Exception as exc:
        log.warning("HCP files: a video could not be stored (%s)", type(exc).__name__)
        return {"outcome": "failed"}
    finally:
        fh.close()


def do_videos(job, api_id, vids, dry, tally, cap, tick=None):
    """The videos of one job that are not here yet. A count-only run adds up how many and how big; a real run copies them one at a time."""
    for att_id, name, url in vids:
        tally["videos_found"] += 1
        if dry:
            try:
                size = _with_fresh_link(api_id, att_id, url, video_size)
            except Exception:                                         # noqa: BLE001 - a size that cannot be read is counted, not fatal
                size = None
            if size is None:
                tally["videos_size_unknown"] += 1
            elif size > cap:
                tally["videos_too_big"] += 1
                tally["videos_over_bytes"] += size
            else:
                tally["videos_would_save"] += 1
                tally["videos_bytes"] += size
            if tick:
                tick()
            continue
        r = fetch_video(api_id, att_id, name, url, cap)
        if r["outcome"] == "saved":
            JobFile.objects.create(job=job, kind=JobFile.Kind.VIDEO, caption=(name or "")[:300], hcp_attachment_id=att_id, file=r["file"])
            tally["saved"] += 1
            tally["saved_bytes"] += r["bytes"]
            tally["videos_saved"] += 1
        elif r["outcome"] == "too_big":
            tally["videos_too_big"] += 1
        elif r["outcome"] == "format":
            tally["videos_other_format"] += 1
        else:
            tally["videos_failed"] += 1
        if tick:
            tick()                                                    # a long clip: show we are alive after each one
        gc.collect()


def do_files(job, api_id, atts, dry, tally, pool=None, videos=False, max_video_bytes=0, tick=None):
    """Save the files of one job that are not here yet, several at a time when a pool is given. Counts into `tally`. With `videos`, the job's videos are dealt with too."""
    tally["jobs_with_files"] += 1
    have = set(job.files.exclude(hcp_attachment_id="").values_list("hcp_attachment_id", flat=True))
    todo, vids = [], []
    for a in atts:
        att_id, name, url = str(a.get("id") or ""), a.get("file_name") or "file", a.get("url") or ""
        kind = classify(name, a.get("file_type", ""))
        tally["files_seen"] += 1
        if not att_id or not url:
            tally["no_link"] += 1
        elif att_id in have:
            tally["already_here"] += 1
        elif kind == "video":
            if videos and max_video_bytes:
                vids.append((att_id, name, url))
                have.add(att_id)
            else:
                tally["videos_skipped"] += 1
        elif dry:
            tally["would_save"] += 1
        else:
            todo.append((att_id, name, url, kind))
            have.add(att_id)                                          # the same file listed twice is copied once
    if todo:
        work = lambda t: fetch_and_store(api_id, t[0], t[1], t[2], t[3])      # noqa: E731
        results = list(pool.map(work, todo)) if pool is not None else [work(t) for t in todo]
        for (att_id, name, _url, _kind), r in zip(todo, results):             # the database is only ever touched here, one thing at a time
            if r["outcome"] == "saved":
                JobFile.objects.create(job=job, kind=r["kind"], caption=name[:300], hcp_attachment_id=att_id, file=r["file"], thumb=r["thumb"])
                tally["saved"] += 1
                tally["saved_bytes"] += r["bytes"]
            elif r["outcome"] == "too_big":
                tally["too_big"] += 1
            else:
                tally["failed"] += 1
        del results
        gc.collect()                                                      # a small host: hand memory back after every job while thousands of pictures go through
    if vids:
        do_videos(job, api_id, vids, dry, tally, max_video_bytes, tick)


def do_page(rows, matcher, jobs_by_pk, dry, tally, max_jobs=0, pool=None, tick=None, videos=False, max_video_bytes=0):
    """One page of Housecall Pro jobs. With max_jobs, stops once that many jobs with files have been dealt with and returns True."""
    for row in rows:
        if max_jobs and tally["jobs_with_files"] >= max_jobs:
            return True
        tally["hcp_jobs_read"] += 1
        pk, why = matcher.find(row.get("invoice_number"))
        if pk is None:
            if why == "ambiguous":
                tally["ambiguous"] += 1
            continue
        tally["jobs_matched"] += 1
        atts = row.get("attachments") or []
        if atts:
            job = jobs_by_pk.get(pk) or Job.objects.get(pk=pk)
            do_files(job, row.get("id", ""), atts, dry, tally, pool, videos, max_video_bytes, tick)
            if tick:
                tick()                                                # progress and "still alive" after every job, so a page of thousands of files never looks stuck
    return bool(max_jobs and tally["jobs_with_files"] >= max_jobs)


# ---- the run ----------------------------------------------------------------------------------------------------------------------------------
def storage_ready():
    return bool(getattr(settings, "USE_R2", False) or getattr(settings, "HCP_FILES_ALLOW_DISK", False))


def is_running(imp):
    return imp.status == HcpFileImport.Status.RUNNING and imp.heartbeat and (timezone.now() - imp.heartbeat).total_seconds() < STALE_SECONDS


def create(user, years, dry, max_jobs=0, videos=False, max_video_mb=100):
    ids, n_open, n_done = eligible_jobs(years)
    return HcpFileImport.objects.create(created_by=user, years=int(years), dry_run=bool(dry), max_jobs=max(0, int(max_jobs or 0)), videos=bool(videos), max_video_mb=max(1, min(2000, int(max_video_mb or 100))),
                                        job_ids=ids, total_jobs=len(ids), result={"open_jobs": n_open, "finished_jobs": n_done})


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


def _page(n):
    return api_get(f"/jobs?page={n}&page_size={PAGE_SIZE}&expand[]=attachments")


def run(import_id):
    imp = HcpFileImport.objects.get(pk=import_id)
    tally = Counter({k: v for k, v in imp.result.items() if isinstance(v, int) and k not in NOT_COUNTS})
    extra = {k: imp.result[k] for k in NOT_COUNTS if k in imp.result}
    pause = getattr(settings, "HCP_FILES_PAUSE", 0.3)
    matcher = Matcher(imp.job_ids)
    jobs_by_pk = {}
    page = imp.done_pages + 1
    workers = max(1, int(os.environ.get("HCP_FILES_WORKERS", "") or getattr(settings, "HCP_FILES_WORKERS", WORKERS)))

    def save(**fields):
        HcpFileImport.objects.filter(pk=imp.pk).update(heartbeat=timezone.now(), result={**extra, **dict(tally)}, **fields)

    def tick():
        if HcpFileImport.objects.filter(pk=imp.pk).values_list("status", flat=True).first() != HcpFileImport.Status.RUNNING:
            raise StopRun
        save(message=f"Page {page:,}: {tally['jobs_with_files']:,} jobs with files done, {tally['saved']:,} files copied ({round(tally['saved_bytes'] / 1_048_576):,} MB)")

    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        while True:
            if HcpFileImport.objects.filter(pk=imp.pk).values_list("status", flat=True).first() != HcpFileImport.Status.RUNNING:
                return                                          # stopped by hand
            data = _page(page) or {}
            total = int(data.get("total_pages") or 0)
            rows = data.get("jobs") or []
            if rows and "hcp_shape" not in extra:               # what the two numbering styles look like, so a mismatch can be seen without anyone's details
                extra["hcp_shape"] = sorted({shape(r.get("invoice_number")) for r in rows[:20]})[:4]
                extra["topside_shape"] = sorted({shape(h) for h in list(matcher.by_id)[:20]})[:4]
            enough = False
            try:
                enough = do_page(rows, matcher, jobs_by_pk, imp.dry_run, tally, imp.max_jobs, pool, tick, imp.videos, imp.max_video_mb * 1_048_576 if imp.videos else 0)
            except (HcpFilesError, StopRun):
                raise
            except Exception as exc:                            # this page could not be used: note it, go on
                log.warning("HCP files: page %s could not be used (%s)", page, type(exc).__name__)
                tally["pages_failed"] += 1
            save(done_pages=page, total_pages=total, message=f"Page {page:,} of {total:,} read" + (f" ({tally['jobs_matched']:,} jobs matched)" if tally["jobs_matched"] else ""))
            if enough:
                save(status=HcpFileImport.Status.DONE, message=f"Trial finished: {tally['jobs_with_files']} jobs with files done, as asked.")
                return
            if not rows or page >= total:
                break
            page += 1
            if pause:
                time.sleep(pause)
        save(status=HcpFileImport.Status.DONE, message="Finished.")
    except StopRun:
        save(message="Stopped. Continue picks up where it left off.")                    # done_pages is not advanced: the page is read again and what is already here is skipped
    except Exception as exc:  # noqa: BLE001 - shown to the person, who can press Continue
        text = str(exc)[:240] if isinstance(exc, HcpFilesError) else f"{type(exc).__name__}"
        save(status=HcpFileImport.Status.FAILED, message=f"Stopped: {text}")
    finally:
        pool.shutdown(wait=False)
