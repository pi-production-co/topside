"""
Logging notes and calls from the customer page and the board side panels.

One entry type picker covers everything: a note on a job, or a call / text /
email with a customer. Kept free of HTML so it can be unit-tested.
"""
from datetime import timedelta

from django.utils import timezone

from .models import Communication, Contact, Job, Note

MAX_BODY = 5000
UNDO_WINDOW = timedelta(minutes=15)   # "Undo" only removes something that was just added

# (value, label) in the order they appear in the picker
ENTRY_TYPES = [
    ("note", "Note"),
    ("call:in", "Call - they called us"),
    ("call:out", "Call - we called them"),
    ("sms:in", "Text - from customer"),
    ("sms:out", "Text - to customer"),
    ("email:in", "Email - from customer"),
    ("email:out", "Email - to customer"),
]
_VALID = {v for v, _ in ENTRY_TYPES}


class LogError(Exception):
    """Something the person can fix; the message is shown to them."""


def add_entry(user, entry_type, body, job_id=None, contact_id=None, for_quickbooks=False):
    """
    Create a Note or Communication. Returns {"kind", "id", "summary", "obj"}.

    Notes need a job. Calls/texts/emails need a customer, which comes from the
    job when only a job is given; a job is optional for them.
    """
    if entry_type not in _VALID:
        raise LogError("Pick what you are logging first.")
    body = (body or "").strip() if isinstance(body, str) else ""
    if len(body) > MAX_BODY:
        raise LogError(f"That is too long ({len(body):,} characters). The limit is {MAX_BODY:,}.")

    job = None
    if job_id not in (None, ""):
        job = Job.objects.select_related("primary_contact").filter(pk=job_id).first() if _is_id(job_id) else None
        if not job:
            raise LogError("That job no longer exists. Refresh the page.")

    if entry_type == "note":
        if not job:
            raise LogError("Notes belong to a job. Pick which job this is about.")
        if not body:
            raise LogError("Write something first.")
        obj = Note.objects.create(job=job, author=user if getattr(user, "pk", None) else None, body=body, for_quickbooks=bool(for_quickbooks))
        return {"kind": "note", "id": obj.pk, "summary": f"Note added to {job.job_number}.", "obj": obj}

    channel, direction = entry_type.split(":")
    contact = None
    if contact_id not in (None, ""):
        contact = Contact.objects.filter(pk=contact_id).first() if _is_id(contact_id) else None
        if not contact:
            raise LogError("That customer no longer exists. Refresh the page.")
    if job and contact and job.primary_contact_id != contact.pk:
        raise LogError("That job belongs to a different customer.")
    contact = contact or (job.primary_contact if job else None)
    if not contact:
        raise LogError("Pick a customer to log this against.")
    obj = Communication.objects.create(
        contact=contact, job=job, channel=channel, direction=direction, body=body, sent_at=timezone.now(), by_staff=True
    )
    label = dict(ENTRY_TYPES)[entry_type].split(" - ")[0].lower()
    return {"kind": "comm", "id": obj.pk, "summary": f"Logged a {label} with {contact.name}.", "obj": obj}


def undo_entry(kind, entry_id):
    """Remove an entry that was added within the last few minutes."""
    model = {"note": Note, "comm": Communication}.get(kind)
    if model is None or not _is_id(entry_id):
        raise LogError("The request was not understood. Refresh the page and try again.")
    obj = model.objects.filter(pk=entry_id).first()
    if not obj:
        return None   # already gone; undoing twice is harmless
    if timezone.now() - obj.created_at > UNDO_WINDOW:
        raise LogError("That was added a while ago. Delete it from the admin if you really want it gone.")
    obj.delete()
    return kind


def job_log(job, limit=5):
    """Newest-first mix of a job's notes and calls/texts/emails, for the side panels."""
    items = []
    for n in job.notes.select_related("author").all()[:limit]:
        who = ""
        if n.author_id:
            who = n.author.get_full_name() or n.author.get_username()
        items.append({"type": "Note", "text": n.body, "at": n.created_at, "who": who, "dir": ""})
    for c in job.communications.all()[:limit]:
        items.append({
            "type": c.get_channel_display(), "text": c.body, "at": c.sent_at, "who": "",
            "dir": c.direction,
        })
    items.sort(key=lambda i: i["at"], reverse=True)
    out = []
    for i in items[:limit]:
        local = timezone.localtime(i["at"])
        i["when"] = f"{local:%b} {local.day}"
        i.pop("at")
        out.append(i)
    return out


def _is_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0
