"""
Job notes to QuickBooks / Intuit Enterprise Suite.

When turned on (QboConnection.push_notes), saving, editing or deleting a note on a job updates the Notes box of that job's
sub-customer in QuickBooks. Topside keeps one labeled block there ([Topside notes] ... [/Topside notes]); anything else typed in
that box (by your accountant, say) is left alone. Only jobs already in QuickBooks (a first invoice has gone over) are touched, so
a note on a lead never creates a customer there. Only notes ticked "Send to QuickBooks" go over. The send runs in the background so saving a note is never slowed or blocked by
QuickBooks; a failure is kept on the job and in the QuickBooks log. Never runs on the demo site.
"""
import hashlib
import logging
import re
import threading

from django.conf import settings
from django.db import close_old_connections, transaction
from django.utils import timezone

from . import changelog, qbo_api
from .models import Job, Note, QboConnection

log = logging.getLogger(__name__)

START, END = "[Topside notes]", "[/Topside notes]"
LIMIT = 2000                      # QuickBooks' limit for a customer's Notes box
PER_NOTE = 400
_BLOCK = re.compile(re.escape(START) + r".*?" + re.escape(END) + r"\n?", re.S)
_locks, _locks_guard = {}, threading.Lock()


def ready():
    if getattr(settings, "DEMO_MODE", False):
        return False
    conn = QboConnection.current()
    return bool(conn.push_notes and conn.status == QboConnection.Status.CONNECTED and conn.realm_id)


def block_for(job, budget=LIMIT):
    """The Topside block for this job (only notes marked Send to QuickBooks), newest first and cut to fit `budget` characters. '' when the job has no notes."""
    notes = list(Note.objects.filter(job=job, for_quickbooks=True).select_related("author").order_by("-pinned", "-created_at"))
    if not notes:
        return ""
    lines, used = [], len(START) + len(END) + 2
    for i, n in enumerate(notes):
        who = (n.author.get_full_name() or n.author.get_username()) if n.author_id else ""
        body = " ".join(n.body.split())
        body = body[:PER_NOTE] + ("..." if len(body) > PER_NOTE else "")
        line = f"{'* ' if n.pinned else ''}{timezone.localtime(n.created_at):%Y-%m-%d}{' ' + who if who else ''}: {body}"
        if used + len(line) + 1 > budget - 40:
            lines.append(f"(+{len(notes) - i} more in Topside)")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join([START, *lines, END])


def merge(existing, block):
    """Put `block` into the Notes text, replacing our old block and keeping everything else. Returns the new text."""
    others = _BLOCK.sub("", existing or "").strip()
    return f"{others}\n\n{block}".strip() if block else others


def _lock(job_id):
    with _locks_guard:
        return _locks.setdefault(job_id, threading.Lock())


def sync(job_id, force=False):
    """Bring the job's Notes box in QuickBooks up to date. Returns {ok, action, message}; never raises."""
    with _lock(job_id):
        try:
            return _sync(job_id, force)
        except Exception:
            log.exception("QuickBooks notes sync failed")
            return {"ok": False, "action": "failed", "message": "Unexpected problem."}


def _sync(job_id, force=False):
    job = Job.objects.filter(pk=job_id).first()
    if not job or not ready():
        return {"ok": False, "action": "skipped", "message": "Sending notes to QuickBooks is turned off."}
    if not job.qbo_id:
        return {"ok": True, "action": "skipped", "message": "This job is not in QuickBooks yet. Its notes go over after its first invoice does."}
    first = block_for(job)
    digest = hashlib.sha1(first.encode()).hexdigest()
    if not force and (digest == job.qbo_notes_hash and not job.qbo_notes_error) or (not force and not first and not job.qbo_notes_hash and not job.qbo_notes_error):
        return {"ok": True, "action": "unchanged", "message": "Nothing new to send."}          # no call to QuickBooks at all
    try:
        with changelog.actor("QuickBooks"):
            cust = qbo_api.get(f"customer/{job.qbo_id}").get("Customer") or {}
            others_len = len(_BLOCK.sub("", cust.get("Notes", "") or "").strip())
            budget = LIMIT - others_len - (2 if others_len else 0)
            block = block_for(job, budget) if budget >= 200 or not first else None
            if block is None:
                return _failed(job, "The Notes box for this job in QuickBooks is nearly full of other text, so Topside's notes were not added.")
            text = merge(cust.get("Notes", ""), block)
            if text == (cust.get("Notes") or "").strip() and not job.qbo_notes_error:
                Job.objects.filter(pk=job.pk).update(qbo_notes_hash=digest, qbo_notes_synced_at=timezone.now())
                return {"ok": True, "action": "unchanged", "message": "QuickBooks already has these notes."}
            token = str(cust.get("SyncToken", "0"))[:20]
            qbo_api.post("customer", {"Id": job.qbo_id, "SyncToken": token, "sparse": True, "Notes": text[:LIMIT]},
                         request_id=f"note{job.pk}-{token}-{digest[:16]}")
    except qbo_api.QboError as exc:
        return _failed(job, str(exc))
    Job.objects.filter(pk=job.pk).update(qbo_notes_hash=digest, qbo_notes_error="", qbo_notes_synced_at=timezone.now())
    return {"ok": True, "action": "updated", "message": "Notes sent to QuickBooks."}


def _failed(job, message):
    Job.objects.filter(pk=job.pk).update(qbo_notes_error=message[:300])
    return {"ok": False, "action": "failed", "message": message[:300]}


def auto(job_id):
    """Called after a note is saved or deleted. Starts the send in the background (inline when settings.QBO_NOTES_INLINE, for tests)."""
    try:
        if not job_id or not ready():
            return
        if getattr(settings, "QBO_NOTES_INLINE", False):
            sync(job_id)
            return
        transaction.on_commit(lambda: threading.Thread(target=_background, args=(job_id,), daemon=True).start())
    except Exception:
        log.exception("Could not start the QuickBooks notes send")


def _background(job_id):
    try:
        sync(job_id)
    finally:
        close_old_connections()


def send_all():
    """Send every job that is in QuickBooks and has notes (the button on the QuickBooks page). Returns (sent, failed)."""
    sent = failed = 0
    for job_id in Job.objects.exclude(qbo_id="").filter(notes__for_quickbooks=True).distinct().values_list("pk", flat=True):
        r = sync(job_id, force=True)
        if r["ok"]:
            sent += r["action"] == "updated"
        else:
            failed += 1
    return sent, failed
