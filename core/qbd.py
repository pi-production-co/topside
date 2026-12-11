"""
QuickBooks Desktop link (core, first stage: read-only).

QuickBooks Desktop cannot be reached from the internet, so the office runs Intuit's Web Connector, which calls this app on a timer, asks "any work for me?",
runs each request against the company file and sends the answer back. This module is Topside's half of that conversation (SOAP over HTTPS) plus the
queue behind it. The first stage only READS: it pulls accounts, customers and jobs, vendors and items so we can match names before anything is posted.

Rules that keep it safe:
  * The Web Connector signs in with its own username and password (stored hashed here). Too many wrong tries and it is turned away for a while.
  * Requests are plain text we build ourselves from a fixed list; nothing from the network is ever run or used to build a query.
  * Responses are parsed with the standard XML parser after refusing any document type declaration (no entity tricks).
  * A request is sent at most once. If a session dies mid-request the job goes back in the queue (reads) or is marked failed (anything that writes).
"""
import re
import secrets
import uuid
from datetime import timedelta
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone

from .models import ChangeLog, QbdJob, QbdLink, QbdRecord, QbdSession

NS = "http://developer.intuit.com/"
MAX_BODY = 25_000_000          # a full item list from a big company file can be several MB
BATCH = 500
LOCKOUT_AFTER, LOCKOUT_FOR = 8, timedelta(minutes=15)
STALE = timedelta(minutes=20)
DEFAULT_QBXML = "13.0"

# kind -> (qbXML request element, record kind it fills, element name of each returned row)
READS = {
    "company": ("CompanyQuery", None, None),
    "accounts": ("AccountQuery", "account", "AccountRet"),
    "customers": ("CustomerQuery", "customer", "CustomerRet"),
    "salesreps": ("SalesRepQuery", "salesrep", "SalesRepRet"),       # r395: the Rep list (initials -> who), so each job's Rep can fill in its Estimator
    "vendors": ("VendorQuery", "vendor", "VendorRet"),
    "unitsets": ("UnitOfMeasureSetQuery", "unitset", "UnitOfMeasureSetRet"),      # a company file with units of measure switched on; without them QuickBooks answers with an error and the rest carries on
    "items": ("ItemQuery", "item", None),            # many row types: ItemServiceRet, ItemInventoryRet, ItemNonInventoryRet ...
}
READ_ORDER = ["company", "accounts", "customers", "salesreps", "vendors", "unitsets", "items"]
LABELS = {"company": "Company details", "accounts": "Chart of accounts", "customers": "Customers and jobs", "salesreps": "Sales reps", "vendors": "Vendors", "unitsets": "Units of measure", "items": "Items and services"}


class QbdError(Exception):
    pass


# ---- setup --------------------------------------------------------------------------------------------------------------------
def link():
    obj, _ = QbdLink.objects.get_or_create(pk=1, defaults={"owner_id": "{" + str(uuid.uuid4()).upper() + "}", "file_id": "{" + str(uuid.uuid4()).upper() + "}"})
    return obj


def _who(user):
    return (user.get_full_name() or user.get_username())[:150]


def _log(user, text):
    ChangeLog.objects.create(user=user, who=_who(user), action=ChangeLog.Action.CHANGED, model="qbdlink", label="QuickBooks Desktop link", object_id=1, object_repr="QuickBooks Desktop link",
                             changes=[{"field": "Note", "old": "", "new": text}])


def reset_password(user):
    """Owner only. Returns the new password, which is shown once and never stored in the clear."""
    if not user.has_perm("core.change_qbdlink"):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    pw = secrets.token_urlsafe(18)
    lk = link()
    lk.password_hash = make_password(pw)
    lk.failed_signins = 0
    lk.save(update_fields=["password_hash", "failed_signins", "updated_at"])
    _log(user, "Made a new Web Connector password.")
    return pw


def new_ids(user):
    """Owner only. Fresh OwnerID and FileID, both at once: the Web Connector refuses a second app whose pair matches one it already has."""
    if not user.has_perm("core.change_qbdlink"):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    lk = link()
    lk.owner_id = "{" + str(uuid.uuid4()).upper() + "}"
    lk.file_id = "{" + str(uuid.uuid4()).upper() + "}"
    lk.save(update_fields=["owner_id", "file_id", "updated_at"])
    _log(user, "Made a new OwnerID and FileID for Topside.qwc.")
    return lk


REFRESH_CHOICES = (0, 1, 3, 6, 12, 24)


def save_settings(user, *, username, enabled, read_only, company_file, writes_allowed=None, refresh_hours=None):
    from django.core.exceptions import PermissionDenied, ValidationError
    if not user.has_perm("core.change_qbdlink"):
        raise PermissionDenied
    username = (username or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,60}", username):
        raise ValidationError("The username can use letters, numbers, dots, dashes and underscores (3 to 60 characters).")
    lk = link()
    if enabled and not lk.password_hash:
        raise ValidationError("Make a password first, then turn the link on.")
    writes = lk.writes_allowed if writes_allowed is None else bool(writes_allowed)
    hours = lk.refresh_hours if refresh_hours is None else refresh_hours
    if writes and read_only:
        raise ValidationError("Untick Read-only first: QuickBooks itself would refuse the changes, so allowing them here would do nothing.")
    if int(hours) not in REFRESH_CHOICES:
        raise ValidationError("Pick one of the refresh choices.")
    old = (lk.username, lk.enabled, lk.read_only, lk.company_file, lk.writes_allowed, lk.refresh_hours)
    lk.username, lk.enabled, lk.read_only, lk.company_file = username, bool(enabled), bool(read_only), (company_file or "").strip()[:300]
    lk.writes_allowed, lk.refresh_hours = writes, int(hours)
    lk.save()
    if not writes_open(lk):                                          # switching writes off also drops anything already waiting to be sent
        for j in QbdJob.objects.filter(status=QbdJob.Status.QUEUED).exclude(kind__in=list(READS)):
            _fail(j, "Not sent: changes to QuickBooks were switched off.")
    if old != (lk.username, lk.enabled, lk.read_only, lk.company_file, lk.writes_allowed, lk.refresh_hours):
        _log(user, f"Link {'on' if lk.enabled else 'off'}, {'read-only' if lk.read_only else 'not read-only'}, changes to QuickBooks {'allowed' if lk.writes_allowed else 'blocked'}, "
                   f"refresh {'every %s hours' % lk.refresh_hours if lk.refresh_hours else 'only when asked'}.")
    return lk


def qwc_file(base_url):
    """The little settings file the office installs into the Web Connector (File > Add an application). base_url like https://topside.example.com"""
    lk = link()
    url = base_url.rstrip("/") + "/qbd/service/"
    return (
        '<?xml version="1.0"?>\n<QBWCXML>\n'
        "  <AppName>Topside</AppName>\n"
        "  <AppID></AppID>\n"
        f"  <AppURL>{escape(url)}</AppURL>\n"
        "  <AppDescription>Sends Topside's bills, invoices and payments to QuickBooks.</AppDescription>\n"
        f"  <AppSupport>{escape(base_url.rstrip('/') + '/')}</AppSupport>\n"
        f"  <CertURL>{escape(url)}</CertURL>\n"
        f"  <UserName>{escape(lk.username)}</UserName>\n"
        f"  <OwnerID>{lk.owner_id}</OwnerID>\n"
        f"  <FileID>{lk.file_id}</FileID>\n"
        "  <QBType>QBFS</QBType>\n"
        + ("  <IsReadOnly>true</IsReadOnly>\n" if lk.read_only else "")
        + "  <Scheduler>\n    <RunEveryNMinutes>5</RunEveryNMinutes>\n  </Scheduler>\n"
        "</QBWCXML>\n"
    )


# ---- the queue -----------------------------------------------------------------------------------------------------------------
def enqueue_reads(user=None):
    """Queue the read-only check. Refuses while earlier work is still waiting."""
    from django.core.exceptions import ValidationError
    if QbdJob.objects.filter(status__in=[QbdJob.Status.QUEUED, QbdJob.Status.SENT]).exists():
        raise ValidationError("Earlier work is still waiting for the Web Connector.")
    jobs = []
    with transaction.atomic():
        for kind in READ_ORDER:
            j = QbdJob.objects.create(kind=kind, requested_by=user)
            j.body = _query_body(kind, j.pk)
            j.save(update_fields=["body", "updated_at"])
            jobs.append(j)
    return jobs


def writes_open(lk=None):
    """True only when someone deliberately allowed changes AND QuickBooks itself is not set read-only."""
    lk = lk or link()
    return bool(lk.enabled and lk.writes_allowed and not lk.read_only)


def enqueue_write(kind, make_body, user=None):
    """The ONLY way anything that changes QuickBooks gets queued. Refuses unless writes are deliberately on. make_body(pk) -> the request without the qbXML wrapper."""
    from django.core.exceptions import ValidationError
    if kind in READS:
        raise ValidationError("That is a read, not a change.")
    if not writes_open():
        raise ValidationError("Changes to QuickBooks are switched off. An owner has to allow them on the QuickBooks link page first.")
    with transaction.atomic():
        j = QbdJob.objects.create(kind=kind, requested_by=user)
        j.body = make_body(j.pk)
        j.save(update_fields=["body", "updated_at"])
    return j


def maybe_refresh(now=None):
    """Queue the read-only pull again when it is due. Called when the Web Connector signs in, so its own schedule drives it. Never stacks on waiting work."""
    from django.core.exceptions import ValidationError
    lk = link()
    if not lk.refresh_hours:
        return False
    now = now or timezone.now()
    last = QbdJob.objects.filter(kind="company").order_by("-id").values_list("created_at", flat=True).first()
    if last is not None and now - last < timedelta(hours=lk.refresh_hours):
        return False
    try:
        enqueue_reads(None)
    except ValidationError:
        return False
    return True


def _query_body(kind, pk, iterator_id=""):
    tag = READS[kind][0]
    if kind == "company":
        return f'<{tag}Rq requestID="{pk}"/>'
    if kind in ("accounts", "unitsets", "salesreps"):          # (unit sets and reps are few; SalesRepQuery has no iterator either) QuickBooks refuses an iterator (and so MaxReturned) on the chart of accounts: "error parsing the provided XML" (0x80040400)
        return f'<{tag}Rq requestID="{pk}"><ActiveStatus>All</ActiveStatus></{tag}Rq>'
    if iterator_id:
        return f'<{tag}Rq requestID="{pk}" iterator="Continue" iteratorID="{escape(iterator_id)}"><MaxReturned>{BATCH}</MaxReturned></{tag}Rq>'
    return f'<{tag}Rq requestID="{pk}" iterator="Start"><MaxReturned>{BATCH}</MaxReturned><ActiveStatus>All</ActiveStatus></{tag}Rq>'


def invoices_number(invoice):
    from . import invoices
    ref = (invoice.source_ref or "").strip()
    return invoices.number(invoice) + (f" (QuickBooks #{ref})" if ref and not ref.startswith("HCP-") else "")       # r373: an invoice from QuickBooks is found there by that number


def clear_waiting(user=None):
    """Owner's emergency brake: everything waiting or half sent is marked failed, so nothing more is asked of QuickBooks."""
    n = 0
    for j in QbdJob.objects.filter(status__in=[QbdJob.Status.QUEUED, QbdJob.Status.SENT]):
        _fail(j, "Cleared by hand.")
        n += 1
    if n:
        _log(user, f"Cleared {n} waiting QuickBooks request{'s' if n != 1 else ''}.")
    return n


def pending():
    return QbdJob.objects.filter(status=QbdJob.Status.QUEUED).exists()


def _requeue_stale():
    cutoff = timezone.now() - STALE
    for j in QbdJob.objects.filter(status=QbdJob.Status.SENT, sent_at__lt=cutoff):
        if j.kind in READS:
            j.status, j.error = QbdJob.Status.QUEUED, "Sent again after the last try went quiet."
            j.save(update_fields=["status", "error", "finished_at", "updated_at"])
        else:
            _fail(j, "QuickBooks never answered; check QuickBooks before sending this again.")


# ---- the Web Connector conversation ---------------------------------------------------------------------------------------------
def authenticate(username, password):
    """-> [ticket, company_file_or_flag]. Flags: 'nvu' not a valid user, 'none' no work, '' use whichever file is open."""
    lk = link()
    now = timezone.now()
    if lk.failed_signins >= LOCKOUT_AFTER and lk.last_failed_signin and now - lk.last_failed_signin < LOCKOUT_FOR:
        return ["", "nvu"]
    ok = bool(lk.enabled and lk.password_hash and secrets.compare_digest((username or "").encode(), lk.username.encode()) and check_password(password or "", lk.password_hash))
    if not ok:
        lk.failed_signins += 1
        lk.last_failed_signin = now
        lk.save(update_fields=["failed_signins", "last_failed_signin", "updated_at"])
        return ["", "nvu"]
    lk.failed_signins, lk.last_contact = 0, now
    lk.save(update_fields=["failed_signins", "last_contact", "updated_at"])
    _requeue_stale()
    QbdSession.objects.filter(created_at__lt=now - timedelta(days=2)).delete()
    ticket = uuid.uuid4().hex
    QbdSession.objects.create(ticket=ticket)
    maybe_refresh(now)
    if not pending():
        return [ticket, "none"]
    return [ticket, lk.company_file]


def _session(ticket):
    return QbdSession.objects.filter(ticket=ticket or "").first()


def _note_host(lk, hcp):
    """The first request of a session carries QuickBooks' own description of itself."""
    if not hcp:
        return
    try:
        root = parse_xml(hcp)
    except QbdError:
        return
    prod = root.find(".//ProductName")
    major, minor = root.findtext(".//MajorVersion", ""), root.findtext(".//MinorVersion", "")
    supported = [e.text for e in root.findall(".//SupportedQBXMLVersion") if e.text]
    lk.qb_product = ((prod.text if prod is not None else "") + (f" {major}.{minor}" if major else ""))[:120]
    lk.qbxml_supported = ",".join(supported)[:200]
    lk.save(update_fields=["qb_product", "qbxml_supported", "updated_at"])


def send_request(ticket, hcp="", company_file="", major="", minor=""):
    """The next queued request, wrapped in qbXML, or '' when there is nothing more to do."""
    s = _session(ticket)
    if s is None:
        return ""
    lk = link()
    version = f"{major}.{minor}" if re.fullmatch(r"\d+", major or "") and re.fullmatch(r"\d+", minor or "") else DEFAULT_QBXML
    if lk.qbxml_version != version:
        lk.qbxml_version = version
        lk.save(update_fields=["qbxml_version", "updated_at"])
    _note_host(lk, hcp)
    with transaction.atomic():
        queued = QbdJob.objects.select_for_update().filter(status=QbdJob.Status.QUEUED)
        if not writes_open(lk):                                      # second lock: a change that somehow got queued is stopped here, never sent
            for blocked in queued.exclude(kind__in=list(READS)):
                _fail(blocked, "Not sent: changes to QuickBooks are switched off.")
            queued = QbdJob.objects.select_for_update().filter(status=QbdJob.Status.QUEUED)
        job = queued.filter(body__contains='iterator="Continue"').order_by("id").first() or queued.order_by("id").first()      # finish a long list before starting the next
        if job is None:
            return ""
        job.status, job.sent_at = QbdJob.Status.SENT, timezone.now()
        job.save(update_fields=["status", "sent_at", "updated_at"])
        s.current_job = job
        s.save(update_fields=["current_job"])
    return f'<?xml version="1.0" encoding="utf-8"?>\n<?qbxml version="{version}"?>\n<QBXML><QBXMLMsgsRq onError="stopOnError">{job.body}</QBXMLMsgsRq></QBXML>'


def receive_response(ticket, response, hresult="", message=""):
    """-> percent done (0-100). Negative means the session failed and getLastError explains."""
    s = _session(ticket)
    if s is None:
        return -1
    job = s.current_job
    if job is None:
        return -1
    if hresult:
        _fail(job, f"QuickBooks stopped the request ({hresult}): {message}"[:500])
        s.last_error = job.error
        s.save(update_fields=["last_error"])
        return -1
    if job.kind not in READS and response:                    # a change we asked for: keep the answer (what QuickBooks made of it, or why not), capped
        job.response = response[:20000]
        job.save(update_fields=["response", "updated_at"])
    try:
        _handle(job, response)
    except QbdError as e:
        _fail(job, str(e)[:500])
    s.finished += 1
    s.current_job = None
    s.save(update_fields=["finished", "current_job"])
    left = QbdJob.objects.filter(status=QbdJob.Status.QUEUED).count()
    return 100 if left == 0 else max(1, min(99, round(100 * s.finished / (s.finished + left))))


def last_error(ticket):
    s = _session(ticket)
    return (s.last_error if s else "Unknown session.") or "No error."


def close_connection(ticket):
    QbdSession.objects.filter(ticket=ticket or "").delete()
    return "OK"


def connection_error(ticket, hresult, message):
    lk = link()
    lk.last_error = f"{hresult}: {message}"[:500]
    lk.save(update_fields=["last_error", "updated_at"])
    return "done"


# ---- reading answers -------------------------------------------------------------------------------------------------------------
_BAD_REF = re.compile(r"&#(?:[xX]([0-9a-fA-F]+)|([0-9]+));")
_BAD_RAW = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _legal(code):
    return code in (9, 10, 13) or 0x20 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD or 0x10000 <= code <= 0x10FFFF


def clean_xml(text):
    """A name typed or pasted into QuickBooks long ago can hold a control character, which XML forbids ("reference to invalid character number").
    One such customer among 90,000 would otherwise throw away the whole batch, so those characters become spaces."""
    def fix(m):
        try:
            code = int(m.group(1), 16) if m.group(1) else int(m.group(2))
        except ValueError:
            return " "
        return m.group(0) if _legal(code) else " "
    return _BAD_RAW.sub(" ", _BAD_REF.sub(fix, text))


def parse_xml(text):
    if not text or len(text) > MAX_BODY:
        raise QbdError("Empty or oversized XML.")
    head = text[:4000].upper()
    if "<!DOCTYPE" in head or "<!ENTITY" in text.upper():
        raise QbdError("XML with a document type declaration is refused.")
    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text)
    text = re.sub(r"<\?qbxml[^>]*\?>", "", text)
    text = clean_xml(text)
    try:
        return ET.fromstring(text.encode("utf-8"))
    except ET.ParseError as e:
        raise QbdError(f"Could not read the answer: {e}")


def _fail(job, msg):
    was_sent = job.status == QbdJob.Status.SENT
    job.status, job.error, job.finished_at = QbdJob.Status.FAILED, msg, timezone.now()
    job.save(update_fields=["status", "error", "finished_at", "updated_at"])
    if job.kind == "invoice_add":
        from . import qbd_invoices
        qbd_invoices.record_failure(job, msg, was_sent)
    elif job.kind in ("payment_add", "invoice_find"):
        from . import qbd_payments
        qbd_payments.record_failure(job, msg, was_sent)
    elif job.kind == "deposit_add":
        from . import qbd_payouts
        qbd_payouts.record_failure(job, msg, was_sent)
    elif job.kind == "po_add":
        from . import qbd_orders
        qbd_orders.record_failure(job, msg, was_sent)
    elif job.kind == "sub_po_add":
        from . import qbd_sub_orders
        qbd_sub_orders.record_failure(job, msg, was_sent)
    elif job.kind in ("po_check", "po_mod"):
        from . import qbd_order_updates
        qbd_order_updates.record_failure(job, msg, was_sent)


def _handle(job, response):
    root = parse_xml(response)
    kind = job.kind
    if kind not in READS:                       # a change we asked for: only "0" means it was made
        return _handle_write(job, root)
    rs = next((e for e in root.iter() if e.tag.endswith("QueryRs")), None)
    if rs is None:
        raise QbdError("QuickBooks sent back something other than a query answer.")
    code = rs.get("statusCode", "")
    if code not in ("0", "1"):                  # 1 = no matches, which is fine for a list that is empty
        raise QbdError(f"QuickBooks said {code}: {rs.get('statusMessage', '')}")
    if kind == "company":
        _note_company(root)
        count = 1
    else:
        count = _store(kind, rs)
    job.result_count += count
    remaining, iterator = int(rs.get("iteratorRemainingCount", "0") or 0), rs.get("iteratorID", "")
    tag = READS[kind][2]
    sig = _signature(rs, (lambda e: e.tag == tag) if tag else (lambda e: e.tag.startswith("Item") and e.tag.endswith("Ret"))) if kind != "company" else ""
    job.chain, job.batch_sig, job.remaining = iterator[:80], sig, remaining
    if len(job.response) < 20000:
        job.response = (job.response + response)[:20000]
    if remaining > 0 and iterator:
        earlier = list(QbdJob.objects.filter(kind=kind, chain=iterator).exclude(pk=job.pk).order_by("-id")[:MAX_BATCHES])
        if len(earlier) >= MAX_BATCHES:
            remaining, why = 0, f"Stopped: {MAX_BATCHES} batches of {kind} and QuickBooks still says {rs.get('iteratorRemainingCount')} to come."
        elif earlier and sig and earlier[0].batch_sig == sig:
            remaining, why = 0, f"Stopped: QuickBooks sent the same {count} {kind} again (it says {rs.get('iteratorRemainingCount')} still to come)."
        elif earlier and earlier[0].remaining is not None and remaining >= earlier[0].remaining:
            remaining, why = 0, f"Stopped: the count of {kind} still to come stopped going down ({rs.get('iteratorRemainingCount')})."
        else:
            why = ""
        if why:
            job.error = why                       # kept below: a stopped list is reported, not hidden
    if remaining > 0 and iterator:
        nxt = QbdJob.objects.create(kind=kind, requested_by=job.requested_by)
        nxt.body = _query_body(kind, nxt.pk, iterator)
        nxt.save(update_fields=["body", "updated_at"])
    job.status, job.finished_at = QbdJob.Status.DONE, timezone.now()
    if "Stopped:" not in (job.error or ""):
        job.error = ""
    job.save()


def _handle_write(job, root):
    rs = next((e for e in root.iter() if e.tag.endswith("Rs") and e.tag != "QBXMLMsgsRs"), None)
    if rs is None:
        raise QbdError("QuickBooks sent back something other than an answer to the change.")
    code = rs.get("statusCode", "")
    if code != "0" and not (job.kind == "invoice_find" and code == "1"):          # 1 = "nothing matched", an answer for a look-up (it says so in words)
        raise QbdError(f"QuickBooks said {code}: {rs.get('statusMessage', '')}")
    if job.kind == "invoice_find":
        from . import qbd_payments
        qbd_payments.record_found(job, rs)
    elif job.kind == "invoice_add":
        from . import qbd_invoices
        qbd_invoices.record_answer(job, rs)
    elif job.kind == "payment_add":
        from . import qbd_payments
        qbd_payments.record_answer(job, rs)
    elif job.kind == "deposit_add":
        from . import qbd_payouts
        qbd_payouts.record_answer(job, rs)
    elif job.kind == "po_add":
        from . import qbd_orders
        qbd_orders.record_answer(job, rs)
    elif job.kind == "sub_po_add":
        from . import qbd_sub_orders
        qbd_sub_orders.record_answer(job, rs)
    elif job.kind == "po_check":
        from . import qbd_order_updates
        qbd_order_updates.record_check(job, rs)
    elif job.kind == "po_mod":
        from . import qbd_order_updates
        qbd_order_updates.record_change(job, rs)
    elif job.kind == "item_unitset":
        from . import qbd_units
        qbd_units.record_answer(job, rs)
    job.result_count += 1
    job.status, job.finished_at, job.error = QbdJob.Status.DONE, timezone.now(), ""
    job.save()


def _note_company(root):
    name = root.findtext(".//CompanyName", "") or root.findtext(".//LegalCompanyName", "")
    lk = link()
    lk.qb_company = name[:200]
    lk.save(update_fields=["qb_company", "updated_at"])


MAX_BATCHES = 400         # 400 x 500 = 200,000 records. A real list can be long (a company file with ~90,000 customers needed ~180 batches); a repeating one is caught by the other two guards


_NO_WHO = {"phones": "", "emails": "", "contact_name": "", "addresses": ""}


def _who_is(e):
    """r409: a customer's or job's phones, emails, contact and addresses, so it can be found when its name differs from Topside's (core/qb_name_check.py)."""
    phones = []
    for tag in ("Phone", "AltPhone", "Mobile"):
        digits = re.sub(r"\D", "", e.findtext(tag, "") or "")
        if digits and digits not in phones:
            phones.append(digits)
    for ac in e.findall("AdditionalContactRef"):                # newer files keep Mobile and the like here
        if "phone" in (ac.findtext("ContactName", "") or "").lower() or "mobile" in (ac.findtext("ContactName", "") or "").lower():
            digits = re.sub(r"\D", "", ac.findtext("ContactValue", "") or "")
            if digits and digits not in phones:
                phones.append(digits)
    emails = []
    for tag in ("Email", "Cc"):
        for one in re.split(r"[\s,;]+", e.findtext(tag, "") or ""):
            one = one.strip().lower()
            if "@" in one and one not in emails:
                emails.append(one)
    who = (e.findtext("Contact", "") or "").strip() or " ".join(x for x in ((e.findtext("FirstName", "") or "").strip(), (e.findtext("LastName", "") or "").strip()) if x)
    lines = []
    for a in list(e.findall("BillAddress")) + list(e.findall("ShipAddress")) + list(e.findall("ShipToAddress")):
        city, zip_code = (a.findtext("City", "") or "").strip(), (a.findtext("PostalCode", "") or "").strip()
        for i in range(1, 6):                                   # Addr1 is often the customer's name; the street is the line that starts with a number
            line = " ".join((a.findtext(f"Addr{i}", "") or "").split())
            if line[:1].isdigit():
                lines.append(f"{line}|{city}|{zip_code}".replace("\n", " "))
                break
    return {"phones": " ".join(phones)[:120], "emails": " ".join(emails)[:300], "contact_name": " ".join(who.split())[:200], "addresses": "\n".join(dict.fromkeys(lines))}


def _signature(rs, tag_filter):
    rows = [e.findtext("ListID", "") for e in rs if tag_filter(e)]
    return f"{rows[0]}|{rows[-1]}|{len(rows)}" if rows else ""


def _store(kind, rs):
    rec_kind, tag = READS[kind][1], READS[kind][2]
    rows = [e for e in rs if (e.tag == tag if tag else e.tag.startswith("Item") and e.tag.endswith("Ret"))]
    now = timezone.now()
    wanted = {}
    for e in rows:
        lid = e.findtext("ListID", "")
        if not lid:
            continue
        full = e.findtext("FullName", "") or e.findtext("Name", "") or e.findtext("Initial", "")
        detail = {"account": e.findtext("AccountType", ""), "item": e.tag[4:-3], "salesrep": e.findtext("SalesRepEntityRef/FullName", "")}.get(rec_kind, "")
        rep = e.findtext("SalesRepRef/FullName", "") if rec_kind == "customer" else ""
        unit_set = e.findtext("UnitOfMeasureSetRef/FullName", "") if rec_kind == "item" else ""
        units = "\n".join(f"{u.findtext('Name', '')}|{u.findtext('Abbreviation', '')}" for u in list(e.findall("BaseUnit")) + list(e.findall("RelatedUnit"))) if rec_kind == "unitset" else ""
        wanted[lid] = {"unit_set": unit_set[:120], "units": units, "full_name": full[:300], "name": e.findtext("Name", "")[:200], "parent_name": e.findtext("ParentRef/FullName", "")[:300], "edit_sequence": e.findtext("EditSequence", "")[:40],
                       "active": (e.findtext("IsActive", "true") or "true").lower() != "false", "detail": detail[:120], "number": e.findtext("AccountNumber", "")[:40],
                       "rep": rep[:41], **(_who_is(e) if rec_kind == "customer" else _NO_WHO)}
    have = {r.list_id: r for r in QbdRecord.objects.filter(kind=rec_kind, list_id__in=list(wanted))}      # two queries for the whole batch, not two per record: lists can be ~90,000 long
    fields = ["full_name", "name", "parent_name", "edit_sequence", "active", "detail", "number", "unit_set", "units", "rep", "phones", "emails", "contact_name", "addresses", "updated_at"]
    fresh, changed = [], []
    for lid, vals in wanted.items():
        r = have.get(lid)
        if r is None:
            fresh.append(QbdRecord(kind=rec_kind, list_id=lid, **vals))
        else:
            for k, v in vals.items():
                setattr(r, k, v)
            r.updated_at = now
            changed.append(r)
    if fresh:
        QbdRecord.objects.bulk_create(fresh)
    if changed:
        QbdRecord.objects.bulk_update(changed, fields, batch_size=250)
    n = len(wanted)
    return n


# ---- SOAP envelope ---------------------------------------------------------------------------------------------------------------
def soap_call(body_bytes):
    """Parse one SOAP request and answer it. Returns the response envelope text."""
    if len(body_bytes) > MAX_BODY:
        raise QbdError("Too large.")
    root = parse_xml(body_bytes.decode("utf-8", errors="replace"))
    body = next((e for e in root if e.tag.endswith("Body")), None)
    call = next(iter(body), None) if body is not None else None
    if call is None:
        raise QbdError("No call in the request.")
    method = call.tag.split("}")[-1]
    arg = lambda n: next((c.text or "" for c in call if c.tag.split("}")[-1] == n), "")      # noqa: E731
    if method == "serverVersion":
        out = "Topside QuickBooks link 1"
    elif method == "clientVersion":
        out = ""
    elif method == "authenticate":
        res = authenticate(arg("strUserName"), arg("strPassword"))
        return _envelope(method, "".join(f"<string>{escape(x)}</string>" for x in res))
    elif method == "sendRequestXML":
        out = send_request(arg("ticket"), arg("strHCPResponse"), arg("strCompanyFileName"), arg("qbXMLMajorVers"), arg("qbXMLMinorVers"))
    elif method == "receiveResponseXML":
        out = str(receive_response(arg("ticket"), arg("response"), arg("hresult"), arg("message")))
    elif method == "getLastError":
        out = last_error(arg("ticket"))
    elif method == "closeConnection":
        out = close_connection(arg("ticket"))
    elif method == "connectionError":
        out = connection_error(arg("ticket"), arg("hresult"), arg("message"))
    else:
        raise QbdError("Unknown call.")
    return _envelope(method, escape(out))


def _envelope(method, inner):
    return ('<?xml version="1.0" encoding="utf-8"?>\n<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>'
            f'<{method}Response xmlns="{NS}"><{method}Result>{inner}</{method}Result></{method}Response></soap:Body></soap:Envelope>')
