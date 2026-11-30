"""
Two-way email: what leads write back shows up on their timeline.

Mail gets in by any of three doors, all ending in ingest():
  - Microsoft 365: Topside reads chosen mailboxes (each estimator's, and optionally the company one) through Microsoft Graph, both what arrives and what they
    send from their own Outlook, so a lead's whole email conversation shows up with no one doing anything. Needs CRM_MS_TENANT, CRM_MS_CLIENT_ID, CRM_MS_CLIENT_SECRET.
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
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime as _datetime
from datetime import timedelta
from datetime import timezone as _tz
from email import policy
from email.utils import parseaddr, parsedate_to_datetime
from types import SimpleNamespace

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import datefmt as _datefmt
from . import branding, estimates, lead_alerts, lead_sequence, measurement_inbox
from .models import Employee, InboxStatus, LeadAlertSettings, LeadEmail, LeadLog, MailboxLink, Prospect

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
def ingest(from_addr, subject, body, message_id="", received=None, headers=None, now=None, direction="in", to_addrs=(), employee=None):
    """Store one message if it is to or from a prospect. Returns the LeadEmail, or None when it was ignored.
    direction "in": a lead wrote to us. direction "out": someone here wrote to a lead (read from their Sent folder)."""
    now = now or timezone.now()
    addr = parseaddr(from_addr or "")[1].strip().lower()
    out = direction == "out"
    if out:
        wanted = [parseaddr(a)[1].strip().lower() for a in to_addrs if a]
        wanted = [a for a in wanted if a and a not in _ours()]
        if not wanted:
            return None
    elif not addr or addr in _ours() or is_robot(addr, subject, headers or {}):
        return None
    if message_id and LeadEmail.objects.filter(message_id=message_id[:300], direction=direction).exists():
        return None
    qs = Prospect.objects.none()
    for a in (wanted if out else [addr]):
        qs = Prospect.objects.filter(email__iexact=a)
        if qs.exists():
            break
    p = qs.exclude(status=Prospect.Status.CONVERTED).order_by("-updated_at").first() or qs.order_by("-updated_at").first()
    if not p:
        return None
    text = strip_quote(body) or (body or "").strip()
    with transaction.atomic():
        # r367: two mailbox reads at once (two people opening lead pages, or a page and the hourly job) both passed the check above
        # for the same new message, so it was stored twice and the team was told twice. Holding the prospect's row while checking again
        # means the second one waits, then sees the first one's copy.
        p = Prospect.objects.select_for_update().get(pk=p.pk)
        if message_id and LeadEmail.objects.filter(message_id=message_id[:300], direction=direction).exists():
            return None
        rec = LeadEmail.objects.create(prospect=p, from_addr=(addr or "")[:254], subject=(subject or "")[:300], body=text[:MAX_BODY], message_id=(message_id or "")[:300],
                                       received_at=received or now, direction=direction, employee=employee, to_addr=(p.email if out else "")[:254], seen=out)
        fields = ["updated_at"]
        if not p.sequence_stopped:
            p.sequence_stopped = True                              # a person is writing to them / they wrote back: no more automatic emails
            fields.append("sequence_stopped")
        if out:
            if not p.first_contact_at:
                p.first_contact_at = received or now               # an estimator emailing them counts as the first contact
                fields.append("first_contact_at")
        else:
            if not p.follow_up_on or p.follow_up_on > timezone.localdate(now):
                p.follow_up_on = timezone.localdate(now)           # puts them on today's call list
                fields.append("follow_up_on")
        p.save(update_fields=fields)
    if not out:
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
    """Read recent mail (every connected door) and take in what leads wrote and what we wrote them. Returns {'found': n, 'error': ''}. Never raises."""
    now = now or timezone.now()
    st = InboxStatus.current()
    out = {"found": 0, "error": ""}
    if graph_configured():
        g = graph_poll(now)
        out["found"] += g["found"]
        out["error"] = g["error"]
    if not imap_configured():
        if not graph_configured():
            out["error"] = "The mailbox is not connected."
        else:
            st.checked_at, st.last_error, st.last_found = now, out["error"][:300], out["found"]
            st.save()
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
                if not raw:
                    continue
                parsed_msg = email.message_from_bytes(raw, policy=policy.default)
                try:
                    kept = measurement_inbox.from_email_message(parsed_msg)                                          # roof measurement report PDFs (core/measurement_inbox.py)
                    if kept:
                        out["reports"] = out.get("reports", 0) + kept
                except Exception:                                      # noqa: BLE001 - reading reports must never stop the lead mail
                    log.exception("Report inbox: reading an email's PDFs failed")
                if from_message(parsed_msg, now):
                    out["found"] += 1
        finally:
            try:
                conn.logout()
            except Exception:                                  # noqa: BLE001
                pass
    except Exception as exc:                                   # noqa: BLE001  a mailbox problem must never break a page or the hourly job
        log.warning("Reading the mailbox failed: %s", exc.__class__.__name__)
        out["error"] = (out["error"] + " " if out["error"] else "") + "Could not read the mailbox: " + ("the sign-in was refused." if "AUTH" in str(exc).upper() or "LOGIN" in str(exc).upper() else f"{exc.__class__.__name__}.")
    st.checked_at, st.last_error, st.last_found = now, out["error"][:300], out["found"]
    st.save()
    return out


def poll_if_stale(now=None, max_age=STALE_SECONDS):
    """Used when someone opens a lead's page, so replies show up without waiting for the hourly job."""
    if not (imap_configured() or graph_configured()):
        return None
    now = now or timezone.now()
    st = InboxStatus.current()
    if st.checked_at and (now - st.checked_at).total_seconds() < max_age:
        return None
    # r367: claim this read first. Only the page that moves checked_at on from the value it saw goes on to read the mailbox; anyone else
    # opening a page meanwhile sees it as just checked, instead of starting a second read of the same mail (poll() sets the real time after).
    if not InboxStatus.objects.filter(pk=st.pk, checked_at=st.checked_at).update(checked_at=now):
        return None
    return poll(now)


# --------------------------------------------------------------------------
# Microsoft 365 (Graph)
# --------------------------------------------------------------------------
GRAPH = "https://graph.microsoft.com/v1.0"
_TOKEN = {"value": "", "until": None}


def graph_configured():
    return bool(os.environ.get("CRM_MS_TENANT") and os.environ.get("CRM_MS_CLIENT_ID") and os.environ.get("CRM_MS_CLIENT_SECRET"))


class GraphError(Exception):
    pass


def _graph_token(now=None):
    now = now or timezone.now()
    if _TOKEN["value"] and _TOKEN["until"] and now < _TOKEN["until"]:
        return _TOKEN["value"]
    data = urllib.parse.urlencode({"client_id": os.environ["CRM_MS_CLIENT_ID"].strip(), "client_secret": os.environ["CRM_MS_CLIENT_SECRET"], "grant_type": "client_credentials",
                                   "scope": "https://graph.microsoft.com/.default"}).encode()
    req = urllib.request.Request(f"https://login.microsoftonline.com/{os.environ['CRM_MS_TENANT'].strip()}/oauth2/v2.0/token", data=data)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise GraphError("Microsoft refused the app's sign-in. Check the tenant, client id and secret (the secret may have expired).") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise GraphError("Could not reach Microsoft.") from exc
    _TOKEN["value"], _TOKEN["until"] = body.get("access_token", ""), now + timedelta(seconds=max(int(body.get("expires_in", 3000)) - 120, 60))
    return _TOKEN["value"]


def _graph_get(url, token):
    """One Graph call -> parsed JSON. Tests replace this."""
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Prefer": 'outlook.body-content-type="text"'})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise GraphError("Microsoft will not let Topside read this mailbox. Check the app has the Mail.Read permission with admin consent, and that any access policy includes this address.") from exc
        if exc.code == 404:
            raise GraphError("That mailbox was not found. Check the address.") from exc
        raise GraphError(f"Microsoft answered {exc.code}.") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise GraphError("Could not reach Microsoft.") from exc


def _stamp_utc(dt):
    return dt.astimezone(_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _messages(address, folder, field, since, token):
    flt = urllib.parse.quote(f"{field} ge {_stamp_utc(since)}")
    select = "id,internetMessageId,subject,from,toRecipients,ccRecipients,body,receivedDateTime,sentDateTime,isDraft,hasAttachments"
    url = f"{GRAPH}/users/{urllib.parse.quote(address)}/mailFolders/{folder}/messages?$filter={flt}&$orderby={field}%20desc&$top=50&$select={select}"
    pages = 0
    while url and pages < 4:
        page = _graph_get(url, token)
        yield from page.get("value", [])
        url, pages = page.get("@odata.nextLink"), pages + 1


def _addr(x):
    return ((x or {}).get("emailAddress") or {}).get("address", "")


def _dt(text):
    try:
        d = _datetime.fromisoformat((text or "").replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=_tz.utc)
    except ValueError:
        return None


def sync_mailbox(link, now=None):
    """Read one mailbox since it was last read. Returns the number of lead emails stored. Raises GraphError."""
    now = now or timezone.now()
    token = _graph_token(now)
    since = (link.last_synced_at - timedelta(minutes=15)) if link.last_synced_at else now - timedelta(days=WINDOW_DAYS)
    found = 0
    for m in _messages(link.address, "inbox", "receivedDateTime", since, token):
        if m.get("isDraft"):
            continue
        try:
            measurement_inbox.from_graph_message(link.address, m, lambda u: _graph_get(u, token), GRAPH)      # roof measurement report PDFs (core/measurement_inbox.py)
        except Exception:                                              # noqa: BLE001 - reading reports must never stop the lead mail
            log.warning("Report inbox: reading a message's PDFs failed")
        body = (m.get("body") or {}).get("content", "")
        if (m.get("body") or {}).get("contentType", "").lower() == "html":
            body = _html_to_text(body)
        if ingest(_addr(m.get("from")), m.get("subject") or "", body, m.get("internetMessageId") or "", _dt(m.get("receivedDateTime")), None, now, "in", (), link.employee):
            found += 1
    if link.employee_id:                                       # the company mailbox only gets its inbox read (Topside's own sends would double up)
        for m in _messages(link.address, "sentitems", "sentDateTime", since, token):
            if m.get("isDraft"):
                continue
            body = (m.get("body") or {}).get("content", "")
            if (m.get("body") or {}).get("contentType", "").lower() == "html":
                body = _html_to_text(body)
            to = [_addr(r) for r in (m.get("toRecipients") or []) + (m.get("ccRecipients") or [])]
            if ingest(link.address, m.get("subject") or "", body, m.get("internetMessageId") or "", _dt(m.get("sentDateTime")), None, now, "out", to, link.employee):
                found += 1
    return found


def graph_poll(now=None):
    """Every enabled mailbox. Never raises. Returns {'found': n, 'error': ''}."""
    now = now or timezone.now()
    out = {"found": 0, "error": ""}
    for link in MailboxLink.objects.filter(enabled=True).select_related("employee"):
        try:
            n = sync_mailbox(link, now)
            link.last_synced_at, link.last_error, link.last_found = now, "", n
            out["found"] += n
        except GraphError as exc:
            link.last_error = str(exc)[:300]
            out["error"] = out["error"] or f"{link.address}: {exc}"[:300]
        except Exception as exc:                               # noqa: BLE001  one bad mailbox must not stop the others or break a page
            log.warning("Reading %s failed: %s", link.address, exc.__class__.__name__)
            link.last_error = f"Could not read it ({exc.__class__.__name__})."
        link.save()
    return out


def sync_links(checked_ids):
    """Setup page: make the set of tracked mailboxes match what was ticked. checked_ids = employee ids; 0 stands for the company mailbox."""
    brand = branding.current()
    keep = set()
    for emp in Employee.objects.filter(active=True):
        addr = (emp.email or (emp.user.email if emp.user_id else "") or "").strip()
        if emp.pk in checked_ids and addr:
            link, _ = MailboxLink.objects.get_or_create(employee=emp, defaults={"address": addr})
            if link.address != addr:
                link.address, link.last_synced_at = addr, None
            link.enabled = True
            link.save()
            keep.add(link.pk)
    if 0 in checked_ids and (brand.company_email or "").strip():
        link, _ = MailboxLink.objects.get_or_create(employee=None, defaults={"address": brand.company_email.strip()})
        link.address, link.enabled = brand.company_email.strip(), True
        link.save()
        keep.add(link.pk)
    MailboxLink.objects.exclude(pk__in=keep).update(enabled=False)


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
    prospect.notes = (prospect.notes + "\n" if prospect.notes else "") + f"{_datefmt.md_clock(timezone.localtime(now))}, {who}: emailed them ({msg.subject})."
    fields = ["notes", "updated_at"]
    if not prospect.first_contact_at:
        prospect.first_contact_at = now
        fields.append("first_contact_at")
    prospect.save(update_fields=fields)
    return msg.subject


def unseen_count():
    return LeadEmail.objects.filter(seen=False, direction="in").count()
