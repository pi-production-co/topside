"""
The report inbox (r333): roof measurement report PDFs from Roofr and RoofOrders arrive (by email, or when someone uploads one) and end up on the right job.

  take_pdf()        one PDF in: read its numbers (core/measurement_pdf.py), keep the file, and try to find the job.
  candidate_jobs()  the jobs at the address printed on the report. The street is compared loosely (Drive = Dr, West = W, no unit numbers), and the zip must agree when both have one.
  auto_attach()     when exactly ONE open job (not Paid, not Lost) is at that address, the report goes straight onto it. Anything less certain waits for a person.
  attach()          puts the PDF on the job as a file AND makes the job's measurement report (squares, pitch, ridge, hip, valley, eave, rake, and a roof section per pitch).
  undo()            takes an attachment back off (the report record and the job file row), so a wrong match costs one click.
Email: from_email_message() reads the PDFs attached to a message (IMAP); from_graph_message() does the same for Microsoft 365. Only PDFs this system recognises are kept from
email, so ordinary attachments never clutter the inbox. The same PDF is never taken twice (its checksum is unique).
"""
import base64
import email
import email.policy
import hashlib
import logging
import re
import urllib.parse
from decimal import Decimal
from email.utils import parsedate_to_datetime

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import measurement_pdf as mp
from .models import Job, JobFile, MeasurementInbox, MeasurementReport, Property, RoofSection

log = logging.getLogger(__name__)
MAX_PDF = 25 * 1024 * 1024
SECTION_MIN_SHARE = 0.01          # a pitch with less than 1% of the roof is kept in the stored numbers but not made into a roof section

ABBR = {"drive": "dr", "street": "st", "avenue": "ave", "av": "ave", "road": "rd", "boulevard": "blvd", "lane": "ln", "court": "ct", "circle": "cir", "place": "pl", "highway": "hwy",
        "parkway": "pkwy", "terrace": "ter", "trail": "trl", "north": "n", "south": "s", "east": "e", "west": "w", "northeast": "ne", "northwest": "nw", "southeast": "se", "southwest": "sw"}


# ---- finding the job --------------------------------------------------------------------------------------------------------------------------
def street_key(text):
    """'1504 West 6th Ave., Apt 2' -> '1504 w 6th ave'. Only the street line; unit numbers and punctuation do not matter."""
    t = (text or "").lower().split(",")[0]
    t = re.sub(r"#.*$", "", t)
    t = re.sub(r"\b(apt|unit|suite|ste)\b.*$", "", t)
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    return " ".join(ABBR.get(w, w) for w in t.split())


def properties_for(parsed):
    key = street_key(parsed.get("street") or parsed.get("address") or "")
    number = re.match(r"\d+", key)
    if not number:
        return []
    zip5 = (parsed.get("zip") or "")[:5]
    out = []
    for p in Property.objects.filter(address__startswith=number.group(0)).only("id", "address", "zip_code"):
        if street_key(p.address) == key and (not zip5 or not p.zip_code or p.zip_code[:5] == zip5):
            out.append(p)
    return out


def candidate_jobs(parsed):
    """-> (every job at the address except Lost ones, newest first; the open ones among them)."""
    props = properties_for(parsed)
    if not props:
        return [], []
    jobs = list(Job.objects.filter(site__in=props).exclude(stage__key="lost").select_related("stage", "primary_contact", "site").order_by("-created_at", "-pk"))
    return jobs, [j for j in jobs if j.stage.key != "paid"]


# ---- taking a PDF in --------------------------------------------------------------------------------------------------------------------------
def take_pdf(data, name="", source="upload", from_addr="", subject="", message_id="", received=None, only_known=False):
    """Keep one PDF and try to attach it. Returns the MeasurementInbox row, or None when it was not kept (not a PDF, too big, already taken in, or unrecognised and only_known)."""
    if not data or len(data) > MAX_PDF or not data[:1024].lstrip().startswith(b"%PDF"):
        return None
    digest = hashlib.sha256(data).hexdigest()
    if MeasurementInbox.objects.filter(sha256=digest).exists():
        return None
    parsed = mp.parse(data)
    if only_known and not parsed["provider"]:
        return None
    item = MeasurementInbox(file_name=(name or "report.pdf")[:200], sha256=digest, provider=parsed["provider"], parsed=mp.as_json(parsed), address=(parsed["address"] or "")[:250], source=source,
                            from_addr=(from_addr or "")[:200], subject=(subject or "")[:300], message_id=(message_id or "")[:300], received_at=received or timezone.now(),
                            note=parsed.get("error", "")[:300])
    try:
        with transaction.atomic():
            item.file.save(f"{digest[:16]}.pdf", ContentFile(data), save=False)
            item.save()
    except IntegrityError:                                                    # the same PDF arrived twice at once
        return None
    try:
        auto_attach(item)
    except Exception:                                                         # noqa: BLE001 - a problem here must never lose the report: it simply waits for a person
        log.exception("Report inbox: automatic attach failed")
    return item


def auto_attach(item):
    """Attach by itself only when it is certain: a report we can read, and exactly one open job at that address."""
    if item.status != MeasurementInbox.Status.NEW or not item.provider or not item.address:
        return None
    _jobs, open_jobs = candidate_jobs(item.parsed)
    if len(open_jobs) == 1:
        return attach(item, open_jobs[0], None, auto=True)
    return None


# ---- attaching, taking back, ignoring ---------------------------------------------------------------------------------------------------------
def _dec(value, places=1):
    return None if value is None else Decimal(str(round(value, places)))


@transaction.atomic
def attach(item, job, user=None, auto=False):
    """File the PDF on the job and (when its numbers were read) make the measurement report. Returns the MeasurementReport or None."""
    item = MeasurementInbox.objects.select_for_update().get(pk=item.pk)
    if item.status == MeasurementInbox.Status.ATTACHED:
        raise ValidationError("That report is already attached to a job.")
    p = item.parsed or {}
    label = {"roofr": "Roofr", "rooforders": "RoofOrders"}.get(item.provider, "Measurement")
    jf = JobFile(job=job, uploaded_by=user if getattr(user, "pk", None) else None, kind=JobFile.Kind.REPORT, caption=f"{label} measurement report"[:300])
    jf.file.name = item.file.name                                             # the PDF is already in storage: the job file points at the same stored file
    jf.save()
    report = None
    if item.provider:
        report = MeasurementReport.objects.create(
            job=job, provider=item.provider if item.provider in dict(MeasurementReport.Provider.choices) else MeasurementReport.Provider.MANUAL, file=jf,
            ordered_at=_report_date(p), total_squares=mp.squares(p.get("total_squares")), predominant_pitch=(p.get("predominant_pitch") or "")[:10],
            ridge_ft=_dec(p.get("ridge_ft")), hip_ft=_dec(p.get("hip_ft")), valley_ft=_dec(p.get("valley_ft")), eave_ft=_dec(p.get("eave_ft")), rake_ft=_dec(p.get("rake_ft")), raw_json=p)
        total = float(p.get("total_sqft") or 0)
        for row in p.get("pitches") or []:
            if total and row["sqft"] / total < SECTION_MIN_SHARE:
                continue
            RoofSection.objects.create(report=report, label=f'{row["pitch"]} pitch'[:50], squares=_dec(row["sqft"] / 100, 2), pitch=row["pitch"][:10])
    MeasurementInbox.objects.filter(pk=item.pk).update(status=MeasurementInbox.Status.ATTACHED, job=job, report=report, job_file=jf, attached_by=user if getattr(user, "pk", None) else None,
                                                       attached_at=timezone.now(), auto=bool(auto), updated_at=timezone.now())
    return report


def _report_date(p):
    from datetime import date
    d = p.get("report_date")
    try:
        return date.fromisoformat(d) if isinstance(d, str) and d else None
    except ValueError:
        return None


@transaction.atomic
def undo(item):
    """Take an attachment back off: the report record and the job's file row go (the PDF stays in the inbox), and the report waits for a job again."""
    item = MeasurementInbox.objects.select_for_update().get(pk=item.pk)
    if item.status != MeasurementInbox.Status.ATTACHED:
        raise ValidationError("That report is not attached.")
    if item.report_id:
        MeasurementReport.objects.filter(pk=item.report_id).delete()
    if item.job_file_id:
        JobFile.objects.filter(pk=item.job_file_id).delete()
    MeasurementInbox.objects.filter(pk=item.pk).update(status=MeasurementInbox.Status.NEW, job=None, report=None, job_file=None, attached_by=None, attached_at=None, auto=False, updated_at=timezone.now())


def ignore(item):
    MeasurementInbox.objects.filter(pk=item.pk, status=MeasurementInbox.Status.NEW).update(status=MeasurementInbox.Status.IGNORED, updated_at=timezone.now())


def waiting_count():
    return MeasurementInbox.objects.filter(status=MeasurementInbox.Status.NEW).count()


# ---- from email -------------------------------------------------------------------------------------------------------------------------------
def _is_pdf(name, ctype):
    return (ctype or "").lower() == "application/pdf" or (name or "").lower().endswith(".pdf")


def _received(msg):
    try:
        d = parsedate_to_datetime(msg["Date"]) if msg["Date"] else None
        if d and timezone.is_naive(d):
            d = timezone.make_aware(d)
        return d if d and d <= timezone.now() else None
    except (TypeError, ValueError):
        return None


def from_email_message(msg):
    """The report PDFs attached to one parsed email (email.message.EmailMessage). Returns how many were kept."""
    kept = 0
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        name = part.get_filename() or ""
        if not _is_pdf(name, part.get_content_type()):
            continue
        try:
            data = part.get_payload(decode=True)
        except Exception:                                                      # noqa: BLE001
            continue
        if take_pdf(data, name, "email", str(msg["From"] or ""), str(msg["Subject"] or ""), (msg["Message-ID"] or "").strip(), _received(msg), only_known=True):
            kept += 1
    return kept


def _looks_like_mime(text):
    head = (text or "")[:6000].lower()
    return "mime-version:" in head or "\ncontent-type:" in head or head.startswith("content-type:")


def from_inbound(files=(), listed=(), raw="", from_addr="", subject="", message_id=""):
    """The report PDFs in an email a mail service posted to Topside's inbound address (core/inbox_views.py). Services send attachments in different ways, all taken here:
    `files` = uploaded files of a form post (SendGrid, Mailgun), `listed` = a list of {Name/name, Content/content (base64), ContentType} (Postmark, Zapier, Make), `raw` = the whole
    email as text (SendGrid raw mode, a Cloudflare Email Worker). Only PDFs this system recognises are kept; nothing else in the email is saved. Returns how many were kept."""
    kept = 0

    def keep(data, name):
        nonlocal kept
        if take_pdf(data, name, "email", from_addr, subject, message_id, None, only_known=True):
            kept += 1

    for f in files or ():
        name = getattr(f, "name", "") or ""
        if _is_pdf(name, getattr(f, "content_type", "")) and (getattr(f, "size", 0) or 0) <= MAX_PDF:
            keep(f.read(MAX_PDF + 1), name)
    for a in (listed if isinstance(listed, (list, tuple)) else ()):
        if not isinstance(a, dict):
            continue
        name = str(a.get("Name") or a.get("name") or a.get("filename") or a.get("FileName") or "")
        ctype = str(a.get("ContentType") or a.get("content_type") or a.get("type") or "")
        content = a.get("Content") or a.get("content") or ""
        if not _is_pdf(name, ctype) or not isinstance(content, str) or len(content) * 3 // 4 > MAX_PDF + 4:
            continue
        try:
            data = base64.b64decode(content, validate=False)
        except Exception:                                                      # noqa: BLE001 - one odd attachment never blocks the rest
            continue
        keep(data, name)
    if raw and _looks_like_mime(raw):
        try:
            msg = email.message_from_bytes(raw.encode("utf-8", "replace") if isinstance(raw, str) else raw, policy=email.policy.default)
            kept += from_email_message(msg)
        except Exception:                                                      # noqa: BLE001
            log.warning("Report inbox: an inbound email could not be read")
    return kept


def from_graph_message(address, message, graph_get, graph_base):
    """The same for one Microsoft 365 message (needs a second call for its attachments). Returns how many PDFs were kept."""
    if not message.get("hasAttachments") or not message.get("id"):
        return 0
    url = f"{graph_base}/users/{urllib.parse.quote(address)}/messages/{urllib.parse.quote(message['id'])}/attachments?$select=id,name,contentType,size,contentBytes"
    kept = 0
    for att in (graph_get(url) or {}).get("value", []):
        if not str(att.get("@odata.type", "")).endswith("fileAttachment") or not _is_pdf(att.get("name"), att.get("contentType")) or int(att.get("size") or 0) > MAX_PDF:
            continue
        try:
            data = base64.b64decode(att.get("contentBytes") or "")
        except Exception:                                                      # noqa: BLE001
            continue
        sender = ((message.get("from") or {}).get("emailAddress") or {}).get("address", "")
        received = None
        try:
            received = timezone.datetime.fromisoformat((message.get("receivedDateTime") or "").replace("Z", "+00:00"))
        except ValueError:
            pass
        if take_pdf(data, att.get("name") or "", "email", sender, message.get("subject") or "", message.get("internetMessageId") or "", received, only_known=True):
            kept += 1
    return kept
