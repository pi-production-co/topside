"""
Two-way email: what leads write back shows up on their timeline.

Mail gets in by either of two doors, both ending in ingest():
  - reading the company mailbox over IMAP (set CRM_IMAP_HOST, CRM_IMAP_USER, CRM_IMAP_PASSWORD; optional CRM_IMAP_PORT, CRM_IMAP_FOLDER).
    It looks at the last few days of mail without marking anything read, so it is safe on a mailbox people use.
  - a web address a mail service can post to (set CRM_INBOUND_SECRET; the address is shown on Setup > Email inbox).
Only mail from someone on the Prospects list is kept; everything else is ignored and not stored. Automatic replies, bounces and our own mail are skipped,
and the same message is never stored twice. When a lead writes back: the automatic emails stop for them, they go on today's call list, and the team is told.
Replying from Topside sends from the company address with Reply-To set to the company email, and is written to the timeline.
Pure Python plus the ORM (no HTML) so it can be unit-tested; the mailbox call (_imap) is swapped in tests.
"""
import email
import imaplib
import logging
import os
import re
from datetime import timedelta
from email import policy
from email.utils import parseaddr, parsedate_to_datetime
from types import SimpleNamespace

from django.conf import settings
from django.utils import timezone

from . import branding, estimates, lead_alerts, lead_sequence
from .models import InboxStatus, LeadAlertSettings, LeadEmail, LeadLog, Prospect

log = logging.getLogger(__name__)
WINDOW_DAYS = 3
MAX_MESSAGES = 200
MAX_BODY = 20000
STALE_SECONDS = 300
ROBOTS = re.compile(r"^(mailer-daemon|postmaster|no-?reply|donotreply|do-not-reply|bounce)", re.I)
AUTO_SUBJECT = re.compile(r"^\s*(out of office|automatic reply|auto(matic)?[- ]?reply|undeliverable|delivery status|autoreply)", re.I)
QUOTE_MARKS = (re.compile(r"^On .{5,200} wrote:\s*$", re.I), re.compile(r"^-{2,}\s*Original Message\s*-{2,}", re.I), re.compile(r"^_{5,}$"))


class InboxError(Exception):
    """Something the person can fix; the message is shown as-is."""


def imap_configured():
    return bool(os.environ.get("CRM_IMAP_HOST") and os.environ.get("CRM_IMAP_USER") and os.environ.get("CRM_IMAP_PASSWORD"))


def secret():
    return os.environ.get("CRM_INBOUND_SECRET", "").strip()


def webhook_url():
    base = getattr(settings, "PUBLIC_URL", "")
    return f"{base}/inbound/email/{secret()}/" if (base and secret()) else ""


# --------------------------------------------------------------------------
# Cleaning
# --------------------------------------------------------------------------
def strip_quote(text):
    """Keep what the person wrote; drop the quoted thread under it."""
    out = []
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        if line.startswith(">"):
            continue
        if out and any(p.match(line.strip()) for p in QUOTE_MARKS):
            break
        out.append(line)
    return "\n".join(out).strip()


def _html_to_text(html):
    html = re.sub(r"(?is)<(script|style).*?</\1>", "", html or "")
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", html)
    text = re.sub(r"<[^>]+>", "", html)
    return re.sub(r"\n{3,}", "\n\n", text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")).strip()


def is_robot(addr, subject, headers):
    local = (addr or "").split("@")[0]
    if ROBOTS.match(local) or AUTO_SUBJECT.match(subject or ""):
        return True
    auto = (headers.get("Auto-Submitted") or "").strip().lower()
    prec = (headers.get("Precedence") or "").strip().lower()
    return bool((auto and auto != "no") or prec in ("bulk", "junk", "auto_reply", "list") or headers.get("X-Autoreply") or headers.get("X-Autorespond"))


def _ours():
    brand = branding.current()
    mine = {parseaddr(settings.DEFAULT_FROM_EMAIL)[1].lower(), (brand.company_email or "").lower()}
    return {a for a in mine if a}


# --------------------------------------------------------------------------
# Taking a message in
# --------------------------------------------------------------------------
def ingest(from_addr, subject, body, message_id="", received=None, headers=None, now=None):
    """Store one message if it is from a prospect. Returns the LeadEmail, or None when it was ignored."""
    now = now or timezone.now()
    addr = parseaddr(from_addr or "")[1].strip().lower()
    if not addr or addr in _ours() or is_robot(addr, subject, headers or {}):
        return None
    if message_id and LeadEmail.objects.filter(message_id=message_id[:300]).exists():
        return None
    p = (Prospect.objects.filter(email__iexact=addr).exclude(status=Prospect.Status.CONVERTED).order_by("-updated_at").first()
         or Prospect.objects.filter(email__iexact=addr).order_by("-updated_at").first())
    if not p:
        return None
    text = strip_quote(body) or (body or "").strip()
    rec = LeadEmail.objects.create(prospect=p, from_addr=addr[:254], subject=(subject or "")[:300], body=text[:MAX_BODY], message_id=(message_id or "")[:300], received_at=received or now)
    fields = ["updated_at"]
    if not p.sequence_stopped:
        p.sequence_stopped = True                              # they wrote back: a person takes over, no more automatic emails
        fields.append("sequence_stopped")
    if not p.follow_up_on or p.follow_up_on > timezone.localdate(now):
        p.follow_up_on = timezone.localdate(now)               # puts them on today's call list
        fields.append("follow_up_on")
    p.save(update_fields=fields)
    _tell_team(p, rec, now)
    return rec


def _tell_team(p, rec, now):
    try:
        s = LeadAlertSettings.current()
        if not s.enabled:
            return
        subject = f"{p.name} replied by email"[:200]
        text = f"{p.name} replied: {rec.subject[:80]}"
        body = f"{p.name} wrote back.\n\nSubject: {rec.subject}\n\n{rec.body[:800]}\n\n" + (f"Open the timeline: {lead_alerts.link().replace('/app/call-queue/', f'/app/prospects/{p.pk}/timeline/')}\n" if lead_alerts.link() else "")
        for e in lead_alerts.recipients(p, s):
            lead_alerts.deliver(e, subject, text, body, s)
    except Exception:                                          # noqa: BLE001  telling the team must never lose the message
        log.exception("Reply alert failed")


def from_message(msg, now=None):
    """Ingest one parsed email.message.EmailMessage."""
    body = ""
    part = msg.get_body(preferencelist=("plain",))
    if part is not None:
        body = part.get_content()
    else:
        html = msg.get_body(preferencelist=("html",))
        body = _html_to_text(html.get_content()) if html is not None else ""
    received = None
    try:
        received = parsedate_to_datetime(msg["Date"]) if msg["Date"] else None
        if received and timezone.is_naive(received):
            received = timezone.make_aware(received)
    except (TypeError, ValueError):
        received = None
    if received and received > (now or timezone.now()) + timedelta(hours=1):
        received = None
    return ingest(msg["From"], msg["Subject"] or "", body, (msg["Message-ID"] or "").strip(), received, dict(msg.items()), now)


# --------------------------------------------------------------------------
# The mailbox
# --------------------------------------------------------------------------
def _imap():
    """A logged-in, folder-selected IMAP connection. Tests replace this."""
    host, port = os.environ["CRM_IMAP_HOST"].strip(), int(os.environ.get("CRM_IMAP_PORT", "993") or 993)
    conn = imaplib.IMAP4_SSL(host, port, timeout=15)
    conn.login(os.environ["CRM_IMAP_USER"].strip(), os.environ["CRM_IMAP_PASSWORD"])
    conn.select(os.environ.get("CRM_IMAP_FOLDER", "INBOX").strip() or "INBOX", readonly=True)
    return conn


def poll(now=None):
    """Read recent mail and take in what lead wrote. Returns {'found': n, 'error': ''}. Never raises."""
    now = now or timezone.now()
    st = InboxStatus.current()
    out = {"found": 0, "error": ""}
    if not imap_configured():
        out["error"] = "The mailbox is not connected."
        return out
    try:
        conn = _imap()
        try:
            since = (timezone.localdate(now) - timedelta(days=WINDOW_DAYS)).strftime("%d-%b-%Y")
            typ, data = conn.search(None, "SINCE", since)
            ids = (data[0] or b"").split()[-MAX_MESSAGES:] if typ == "OK" else []
            for i in ids:
                typ, parts = conn.fetch(i, "(BODY.PEEK[])")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None) if typ == "OK" else None
                if raw and from_message(email.message_from_bytes(raw, policy=policy.default), now):
                    out["found"] += 1
        finally:
            try:
                conn.logout()
            except Exception:                                  # noqa: BLE001
                pass
    except Exception as exc:                                   # noqa: BLE001  a mailbox problem must never break a page or the hourly job
        log.warning("Reading the mailbox failed: %s", exc.__class__.__name__)
        out["error"] = "Could not read the mailbox: " + ("the sign-in was refused." if "AUTH" in str(exc).upper() or "LOGIN" in str(exc).upper() else f"{exc.__class__.__name__}.")
    st.checked_at, st.last_error, st.last_found = now, out["error"][:300], out["found"]
    st.save()
    return out


def poll_if_stale(now=None, max_age=STALE_SECONDS):
    """Used when someone opens a lead's page, so replies show up without waiting for the hourly job."""
    if not imap_configured():
        return None
    now = now or timezone.now()
    st = InboxStatus.current()
    if st.checked_at and (now - st.checked_at).total_seconds() < max_age:
        return None
    return poll(now)


# --------------------------------------------------------------------------
# Replying
# --------------------------------------------------------------------------
def reply(prospect, user, subject, body, now=None):
    now = now or timezone.now()
    subject, body = (subject or "").strip()[:200], (body or "").strip()
    if not body:
        raise InboxError("Write a message first.")
    if not prospect.email:
        raise InboxError("This lead has no email address.")
    if prospect.email_opt_out:
        raise InboxError("This lead asked not to be emailed.")
    if not estimates.email_ready():
        raise InboxError("Email is not set up on the server yet.")
    brand = branding.current()
    msg = lead_sequence.build_message(prospect, SimpleNamespace(subject=subject or "Re: your roof", body=body), brand)
    try:
        msg.send()
    except Exception as exc:                                   # noqa: BLE001
        raise InboxError(estimates.mail_error_detail(exc)) from exc
    from .models import Employee
    emp = Employee.objects.filter(user=user).first() if getattr(user, "pk", None) else None
    who = (getattr(user, "get_full_name", lambda: "")() or getattr(user, "get_username", lambda: "")() or "someone").strip()
    LeadLog.objects.create(prospect=prospect, employee=emp, who=who[:150], outcome="email", note=(msg.subject + "\n" + body)[:1000], at=now)
    prospect.notes = (prospect.notes + "\n" if prospect.notes else "") + f"{timezone.localtime(now).strftime('%b %-d, %-I:%M %p')}, {who}: emailed them ({msg.subject})."
    fields = ["notes", "updated_at"]
    if not prospect.first_contact_at:
        prospect.first_contact_at = now
        fields.append("first_contact_at")
    prospect.save(update_fields=fields)
    return msg.subject


def unseen_count():
    return LeadEmail.objects.filter(seen=False).count()
