"""
Printable and emailable estimates.

One estimate prints as a single option. A job with Good / Better / Best estimates of the same version
prints them together on one page so the customer can compare and pick. Cost and margin are never shown.
"""
from datetime import timedelta
from email.utils import formataddr, parseaddr

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from django.utils import timezone

from . import branding
from .models import Communication, Estimate

TIER_ORDER = {"single": 0, "good": 1, "better": 2, "best": 3}
_NOT_REAL = ("console.EmailBackend", "dummy.EmailBackend")


def mail_error_detail(exc):
    """What the mail server said, for the error shown to the office (never includes the password or key)."""
    import smtplib

    def clean(raw):
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        return " ".join(text.split())[:240]

    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        bits = [f"{who}: {code} {clean(msg)}" for who, (code, msg) in exc.recipients.items()]
        return f"{exc.__class__.__name__}: " + "; ".join(bits)
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"{exc.__class__.__name__}: {exc.smtp_code} {clean(exc.smtp_error)}"
    if isinstance(exc, smtplib.SMTPException) or isinstance(exc, OSError):
        return f"{exc.__class__.__name__}: {clean(str(exc))}" if str(exc) else exc.__class__.__name__
    return exc.__class__.__name__


class EmailError(Exception):
    """Something the person can fix (no address, mail not set up) or a send that failed."""


def money(cents):
    c = int(cents or 0)
    return f"-${abs(c) / 100:,.2f}" if c < 0 else f"${c / 100:,.2f}"


def email_ready():
    """True when a real mail account is set up (otherwise mail only prints to the server's console)."""
    backend = (getattr(settings, "MAILERS", {}).get("default") or {}).get("BACKEND", "")
    return bool(backend) and not backend.endswith(_NOT_REAL)


def group(estimate, only=False):
    """The estimates printed together: this one, or all Good/Better/Best of the same job and version."""
    if only or estimate.tier == Estimate.Tier.SINGLE:
        return [estimate]
    sibs = list(Estimate.objects.filter(job=estimate.job, version=estimate.version).exclude(tier=Estimate.Tier.SINGLE))
    sibs.sort(key=lambda e: TIER_ORDER.get(e.tier, 9))
    return sibs or [estimate]


def number(estimate):
    return f"{estimate.job.job_number or 'J'}-{estimate.version}"


def _qty(q):
    text = format(q.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _pct(rate):
    return format((rate * 100).normalize(), "f")


def _option(est):
    lines = [{"description": ln.description, "qty": _qty(ln.quantity), "unit": money(ln.unit_price_cents), "total": money(ln.total_cents)}
             for ln in est.lines.all()]
    return {
        "id": est.pk, "label": "" if est.tier == Estimate.Tier.SINGLE else est.get_tier_display(),
        "lines": lines, "subtotal": money(est.subtotal_cents),
        "tax_pct": _pct(est.tax_rate) if est.tax_rate else "", "tax": money(est.tax_cents),
        "total": money(est.total_cents), "notes": est.notes.strip(),
    }


def build(estimate, request=None, only=False):
    """Everything the printed page and the email need, as plain text and numbers."""
    estimate = Estimate.objects.select_related("job__primary_contact", "job__site").get(pk=estimate.pk)
    members = group(estimate, only)
    job = estimate.job
    brand = branding.current(request)
    site = job.site
    when = timezone.localdate(estimate.sent_at or estimate.created_at)
    valid = when + timedelta(days=brand.estimate_valid_days) if brand.estimate_valid_days else None
    logo = brand.logo or brand.icon
    try:
        logo_url = logo.url if logo else ""
    except ValueError:
        logo_url = ""
    company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
    return {
        "company": company, "color": brand.primary_color or branding.STOCK_COLOR,
        "phone": brand.company_phone, "company_email": brand.company_email, "company_address": brand.company_address,
        "license": brand.license_number, "terms": brand.estimate_terms.strip(), "logo_url": logo_url,
        "number": number(estimate), "date": f"{when:%B} {when.day}, {when.year}",
        "valid_until": f"{valid:%B} {valid.day}, {valid.year}" if valid else "",
        "customer": job.primary_contact.name, "greeting": job.primary_contact.greeting_name, "customer_phone": job.primary_contact.phone, "customer_email": job.primary_contact.email,
        "address": ", ".join(x for x in [site.address, site.city, site.state, site.zip_code] if x),
        "job_label": job.job_number or "", "job_type": job.get_job_type_display() if hasattr(job, "get_job_type_display") else "",
        "options": [_option(e) for e in members], "ids": [e.pk for e in members],
        "multi": len(members) > 1, "has_siblings": estimate.tier != Estimate.Tier.SINGLE and Estimate.objects.filter(job=job, version=estimate.version).exclude(tier=Estimate.Tier.SINGLE).count() > 1,
        "estimate_id": estimate.pk,
    }


def default_subject(doc):
    return f"Your roof estimate from {doc['company']}" if doc["company"] else "Your roof estimate"


def default_message(doc):
    first = doc.get("greeting") or (doc["customer"] or "").split(" ")[0] or "there"
    contact = f"call {doc['phone']} or " if doc["phone"] else ""
    return (f"Hi {first},\n\nThank you for the chance to look at your roof at {doc['address']}. "
            f"Your estimate is below.\n\nIf you have any questions, {contact}just reply to this email.\n\nThank you" + (f",\n{doc['company']}" if doc["company"] else "."))


def _text_version(doc, message):
    out = [message.strip(), ""]
    if doc.get("link"):
        out += [f"View, accept or ask a question online: {doc['link']}", ""]
    out += [f"ESTIMATE {doc['number']} - {doc['date']}"]
    if doc["valid_until"]:
        out.append(f"Valid until {doc['valid_until']}")
    out.append(f"For: {doc['customer']}, {doc['address']}")
    for o in doc["options"]:
        out += ["", (o["label"] + " option").strip() if o["label"] else "Estimate"]
        out += [f"  {ln['description']}  ({ln['qty']} x {ln['unit']})  {ln['total']}" for ln in o["lines"]]
        out.append(f"  Subtotal {o['subtotal']}")
        if o["tax_pct"]:
            out.append(f"  Tax ({o['tax_pct']}%) {o['tax']}")
        out.append(f"  TOTAL {o['total']}")
        if o["notes"]:
            out += ["", o["notes"]]
    if doc["terms"]:
        out += ["", doc["terms"]]
    return "\n".join(out)


def send_email(estimate, to, subject, message, user=None, request=None, only=False):
    """
    Email the estimate (a branded HTML copy of what prints) and record it: a note on the job's
    communications, and any Draft estimate in it becomes Sent. Raises EmailError with a plain reason.
    """
    if not email_ready():
        raise EmailError("Email is not set up yet. Ask whoever runs the CRM to add the mail settings.")
    to = (to or "").strip()
    try:
        validate_email(to)
    except ValidationError:
        raise EmailError("That doesn't look like an email address.")
    subject = " ".join((subject or "").split())[:200] or default_subject(build(estimate, request, only))
    message = (message or "").strip()
    doc = build(estimate, request, only)
    from . import estimate_share as share
    doc["link"] = share.public_url(Estimate.objects.get(pk=estimate.pk), request) if request is not None else ""   # works once the send below succeeds
    base = request.build_absolute_uri("/") if request is not None else ""
    logo = doc["logo_url"]
    if logo and base and logo.startswith("/"):
        logo = base.rstrip("/") + logo
    html = render_to_string("core/estimate_email.html", {"doc": doc, "message": message, "logo": logo})
    brand = branding.current(request)
    name, addr = parseaddr(settings.DEFAULT_FROM_EMAIL)
    msg = EmailMultiAlternatives(subject, _text_version(doc, message), formataddr((doc["company"], addr or settings.DEFAULT_FROM_EMAIL)) if doc["company"] else (addr or settings.DEFAULT_FROM_EMAIL), [to],
                                 reply_to=[brand.company_email] if brand.company_email else None)
    msg.attach_alternative(html, "text/html")
    try:
        msg.send()
    except Exception as exc:                       # network, wrong password, refused address ...
        import logging
        logging.getLogger(__name__).warning("Estimate email failed: %s", mail_error_detail(exc))
        raise EmailError(f"The email could not be sent ({mail_error_detail(exc)}). Nothing was changed.") from exc
    now = timezone.now()
    ests = list(Estimate.objects.filter(pk__in=doc["ids"]).select_related("job__primary_contact"))
    job = ests[0].job
    Communication.objects.create(job=job, contact=job.primary_contact, channel=Communication.Channel.EMAIL,
                                 direction=Communication.Direction.OUT, sent_at=now,
                                 body=f"Emailed estimate {doc['number']} to {to}.\nSubject: {subject}\n\n{message}")
    for e in ests:
        if e.status == Estimate.Status.DRAFT:
            e.status = Estimate.Status.SENT
        if not e.sent_at:
            e.sent_at = now
        e.save(update_fields=["status", "sent_at", "updated_at"])
    share.set_only(estimate, only)
    return ests
