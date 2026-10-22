"""
@mentions in job notes (r178).

Type @Sarah or @SarahPauli in a note. A first name works when only one active person has it; a full name works with the space left out
(the box that pops up as you type fills it in). Each person mentioned gets a Mention: it shows on their Mentions page and on My Day until
they press "Got it", and they get an email when mail is set up and they have an address. Writing yourself in a note does nothing; editing a
note never mentions the same person twice; a name that matches nobody (or two people) stays plain text.

Pure data layer (no HTML) so it can be unit-tested; the page is in core/mention_views.py.
"""
import logging
import re
from html import escape

from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse
from django.utils import timezone

from . import branding, estimates, myday
from .models import Employee, Mention

log = logging.getLogger(__name__)
TOKEN = re.compile(r"(?<![\w@])@([A-Za-z][A-Za-z.'_-]{0,59})")
MAX_PER_NOTE = 10


def _norm(text):
    return re.sub(r"[^a-z]", "", (text or "").lower())


def directory():
    """({normalized full name: employee}, {normalized first name: [employees]}) for active people."""
    full, first = {}, {}
    for e in Employee.objects.filter(active=True).order_by("pk"):
        full.setdefault(_norm(e.name), e)
        first.setdefault(_norm((e.name or "").split(" ")[0]), []).append(e)
    return full, first


def resolve(token, d=None):
    """The one active employee this @token means, or None."""
    full, first = d or directory()
    t = _norm(token)
    if not t:
        return None
    if t in full:
        return full[t]
    people = first.get(t, [])
    return people[0] if len(people) == 1 else None


def find(body):
    """[(token text, employee)] in the order they appear, each person once."""
    if "@" not in (body or ""):
        return []
    d, seen, out = directory(), set(), []
    for m in TOKEN.finditer(body):
        e = resolve(m.group(1), d)
        if e and e.pk not in seen:
            seen.add(e.pk)
            out.append((m.group(0), e))
        if len(out) >= MAX_PER_NOTE:
            break
    return out


def render_html(body):
    """The note text, escaped, with line breaks and each real @mention highlighted."""
    text = body or ""
    if "@" not in text:
        return escape(text).replace("\n", "<br>")
    d, out, pos = directory(), [], 0
    for m in TOKEN.finditer(text):
        e = resolve(m.group(1), d)
        if not e:
            continue
        out.append(escape(text[pos:m.start()]))
        out.append(f'<span class="mention" title="{escape(e.name)}">@{escape(e.name)}</span>')
        pos = m.end()
    out.append(escape(text[pos:]))
    return "".join(out).replace("\n", "<br>")


# ---- saving ------------------------------------------------------------------------------
def sync(note):
    """Make the mentions match the note text. Adds new ones (and emails them); a mention already seen stays seen. Returns the new Mentions."""
    author_emp = myday.employee_for(note.author) if note.author_id else None
    want = {e.pk: e for _, e in find(note.body) if not (author_emp and e.pk == author_emp.pk)}
    have = {m.employee_id: m for m in note.mentions.all()}
    for pk, m in have.items():
        if pk not in want and not m.seen_at:
            m.delete()
    made = []
    for pk, e in want.items():
        if pk not in have:
            made.append(Mention.objects.create(note=note, employee=e))
    for m in made:
        notify(m)
    return made


def _email_for(emp):
    return (emp.email or (emp.user.email if emp.user_id else "") or "").strip()


def job_url(note):
    base = getattr(settings, "PUBLIC_URL", "")
    return f"{base}{reverse('mentions')}" if base else ""


def notify(mention):
    """Email the person (best effort: never blocks saving a note)."""
    emp, note = mention.employee, mention.note
    to = _email_for(emp)
    if not to or not estimates.email_ready():
        return False
    who = (note.author.get_full_name() or note.author.get_username()) if note.author_id else "Someone"
    job = note.job
    company = branding.site_title()
    link = job_url(note)
    body = (f"Hi {(emp.name or '').split(' ')[0] or 'there'},\n\n{who} mentioned you in a note on {job.job_number} ({job.primary_contact.name}, {job.site.address}):\n\n"
            f"{note.body.strip()[:600]}\n\n" + (f"See it here: {link}\n\n" if link else "") + f"{company}")
    try:
        send_mail(f"{who} mentioned you on job {job.job_number}"[:200], body, settings.DEFAULT_FROM_EMAIL, [to], fail_silently=False)
    except Exception as exc:                                   # noqa: BLE001  a mail problem must not undo a note
        log.warning("Mention email failed: %s", estimates.mail_error_detail(exc))
        return False
    mention.emailed_at = timezone.now()
    mention.save(update_fields=["emailed_at", "updated_at"])
    return True


# ---- reading --------------------------------------------------------------------------------
def for_employee(emp, unseen_only=False, limit=100):
    if not emp:
        return Mention.objects.none()
    qs = Mention.objects.filter(employee=emp).select_related("note__job__primary_contact", "note__job__site", "note__author")
    if unseen_only:
        qs = qs.filter(seen_at__isnull=True)
    return qs.order_by("seen_at", "-created_at")[:limit]


def unseen_count(emp):
    return Mention.objects.filter(employee=emp, seen_at__isnull=True).count() if emp else 0


def mark_seen(emp, ids=None):
    qs = Mention.objects.filter(employee=emp, seen_at__isnull=True)
    if ids is not None:
        qs = qs.filter(pk__in=ids)
    return qs.update(seen_at=timezone.now())


def sees_mentions(request):
    return myday.employee_for(request.user) is not None
