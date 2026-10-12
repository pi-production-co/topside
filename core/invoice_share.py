"""
The customer's online invoice: a private link they can open on a phone to see what they owe.

Same idea as the estimate link (core/estimate_share.py): a long random token in the address, so anyone with the
link can open it and nobody can guess it. It only works once the invoice has been sent (emailed, or "Make link live"
pressed), and never for a void invoice. Cost and margin are never part of the page.

This release shows the invoice, the balance and who to call. Paying online is not live yet: `pay_online_ready()` is
the one switch a later release flips when the QuickBooks payment page is connected. The demo site has a pretend Pay
button so the whole flow can be shown with fictional data (it records a fictional payment, nothing else).

Pure data layer (no HTML) so it can be unit-tested; core/invoice_share_views.py holds the views.
"""
import logging
import secrets
from email.utils import formataddr, parseaddr

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.db.models import F
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from . import branding, changelog, estimates, invoices, qbo_invoices
from .estimate_share import (  # noqa: F401  (client_ip is re-exported for the views)
    _BOTS,
    _when,
    client_ip,
)
from .models import Communication, Invoice, Payment, QboConnection

log = logging.getLogger(__name__)


class InvoiceLinkError(Exception):
    """Something the office or the customer can fix; the message is shown to them."""


# --------------------------------------------------------------------------
# The link
# --------------------------------------------------------------------------
def ensure_token(invoice):
    if not invoice.share_token:
        invoice.share_token = secrets.token_urlsafe(32)
        invoice.save(update_fields=["share_token", "updated_at"])
    return invoice.share_token


def new_token(invoice):
    """Replace the link. The old address stops working at once."""
    invoice.share_token = secrets.token_urlsafe(32)
    invoice.save(update_fields=["share_token", "updated_at"])
    return invoice.share_token


def public_url(invoice, request=None):
    path = reverse("invoice_public", args=[ensure_token(invoice)])
    return request.build_absolute_uri(path) if request is not None else path


def make_live(invoice):
    """Mark a draft as Sent so the link works. Returns True when something changed. A void invoice cannot be shared."""
    if invoice.status == Invoice.Status.VOID:
        raise InvoiceLinkError("This invoice is void, so it has no customer link.")
    changed = False
    if invoice.status == Invoice.Status.DRAFT:
        invoice.status = Invoice.Status.SENT
        changed = True
    if not invoice.sent_at:
        invoice.sent_at = timezone.now()
        changed = True
    if changed:
        invoice.save(update_fields=["status", "sent_at", "updated_at"])
    ensure_token(invoice)
    qbo_invoices.auto(invoice)           # best effort: the customer's link works even if QuickBooks is down
    return changed


def find(token):
    """The invoice for a link, or None (unknown token, not sent yet, or void)."""
    if not token or len(token) > 64:
        return None
    inv = Invoice.objects.select_related("job__primary_contact", "job__site").filter(share_token=token).first()
    if not inv or inv.status != Invoice.Status.SENT or not inv.sent_at:
        return None
    return inv


def summary(invoice):
    """What the office sees about the link on the invoice page."""
    if not invoice.share_token or invoice.status != Invoice.Status.SENT:
        return {"live": False, "viewed": False, "text": "The customer link is not live yet."}
    if invoice.view_count:
        n = invoice.view_count
        return {"live": True, "viewed": True, "text": f"Opened {n} time{'s' if n != 1 else ''}. First {_when(invoice.first_viewed_at)}, last {_when(invoice.last_viewed_at)}."}
    return {"live": True, "viewed": False, "text": "Not opened yet."}


def record_view(invoice, request):
    """Count a real customer opening the page: not staff, not link-preview robots."""
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and user.is_staff:
        return False
    agent = (request.META.get("HTTP_USER_AGENT") or "").lower()
    if not agent or any(b in agent for b in _BOTS):
        return False
    now = timezone.now()
    Invoice.objects.filter(pk=invoice.pk).update(view_count=F("view_count") + 1, last_viewed_at=now)
    Invoice.objects.filter(pk=invoice.pk, first_viewed_at__isnull=True).update(first_viewed_at=now)
    return True


# --------------------------------------------------------------------------
# Paying
# --------------------------------------------------------------------------
def pay_url(invoice):
    """QuickBooks' payment page for this invoice, or '' (not sent there yet, paying online turned off, or QuickBooks gave no page)."""
    if getattr(settings, "DEMO_MODE", False) or not invoice or not invoice.qbo_pay_url:
        return ""
    conn = QboConnection.current()
    return invoice.qbo_pay_url if conn.online_pay and conn.status == QboConnection.Status.CONNECTED else ""


def pay_online_ready():
    """
    True when the customer page may show the demo's pretend Pay button (demo site only, fictional data). On the real site the
    Pay button is a link to QuickBooks' own payment page: see pay_url().
    """
    return bool(getattr(settings, "DEMO_MODE", False))


def demo_pay(invoice):
    """The demo's pretend Pay button: records a fictional card payment for the whole balance. Refuses outside the demo."""
    if not getattr(settings, "DEMO_MODE", False):
        raise InvoiceLinkError("Online payment is not available yet. Please call us to pay.")
    invoice = Invoice.objects.get(pk=invoice.pk)
    if invoice.status != Invoice.Status.SENT:
        raise InvoiceLinkError("This invoice is not open for payment.")
    balance = invoice.balance_cents
    if balance <= 0:
        raise InvoiceLinkError("This invoice is already paid. Thank you!")
    with changelog.actor("Customer (online link)"):
        Payment.objects.create(invoice=invoice, method=Payment.Method.CARD, amount_cents=balance, received_at=timezone.localdate(),
                               reference="Demo online payment (no real money)")
    return balance


# --------------------------------------------------------------------------
# Email the link
# --------------------------------------------------------------------------
def default_subject(doc):
    return f"Your invoice from {doc['company']}" if doc["company"] else "Your invoice"


def default_message(doc):
    first = (doc["customer"] or "").split(" ")[0] or "there"
    contact = f"call {doc['phone']} or " if doc["phone"] else ""
    return (f"Hi {first},\n\nHere is your invoice for the work at {doc['address']}. You can open it online, see what is owed and print a copy.\n\n"
            f"If you have any questions, {contact}just reply to this email.\n\nThank you" + (f",\n{doc['company']}" if doc["company"] else "."))


def share_text(invoice, request=None):
    """A short text message the office can paste into their phone."""
    first = (invoice.job.primary_contact.name or "").split(" ")[0] or "there"
    return f"Hi {first}, here is your invoice: {public_url(invoice, request)}"


def _text_version(doc, message):
    out = [message.strip(), "", f"View your invoice online: {doc['link']}", "", f"INVOICE {doc['number']} - {doc['date']}"]
    if doc["due"]:
        out.append(f"Due {doc['due']}")
    out += [f"Total {doc['total']}", f"Paid {doc['paid']}", f"BALANCE DUE {doc['balance']}"]
    return "\n".join(out)


def send_link(invoice, to, subject, message, request=None):
    """
    Email the customer a short note with the invoice link and the balance, make the link live, and save it on the job's
    communications. Raises InvoiceLinkError with a plain reason; nothing is changed when the email fails.
    """
    if not estimates.email_ready():
        raise InvoiceLinkError("Email is not set up yet. Ask whoever runs the CRM to add the mail settings.")
    to = (to or "").strip()
    try:
        validate_email(to)
    except ValidationError:
        raise InvoiceLinkError("That doesn't look like an email address.")
    if invoice.status == Invoice.Status.VOID:
        raise InvoiceLinkError("This invoice is void, so it has no customer link.")
    token = ensure_token(invoice)
    path = reverse("invoice_public", args=[token])
    doc = invoices.build(invoice, request)
    doc["link"] = request.build_absolute_uri(path) if request is not None else path
    subject = " ".join((subject or "").split())[:200] or default_subject(doc)
    message = (message or "").strip()
    base = request.build_absolute_uri("/") if request is not None else ""
    logo = doc["logo_url"]
    if logo and base and logo.startswith("/"):
        logo = base.rstrip("/") + logo
    html = render_to_string("core/invoice_email.html", {"doc": doc, "message": message, "logo": logo})
    brand = branding.current(request)
    _, addr = parseaddr(settings.DEFAULT_FROM_EMAIL)
    sender = formataddr((doc["company"], addr or settings.DEFAULT_FROM_EMAIL)) if doc["company"] else (addr or settings.DEFAULT_FROM_EMAIL)
    msg = EmailMultiAlternatives(subject, _text_version(doc, message), sender, [to], reply_to=[brand.company_email] if brand.company_email else None)
    msg.attach_alternative(html, "text/html")
    try:
        msg.send()
    except Exception as exc:
        log.warning("Invoice link email failed: %s", estimates.mail_error_detail(exc))
        raise InvoiceLinkError(f"The email could not be sent ({estimates.mail_error_detail(exc)}). Nothing was changed.") from exc
    make_live(invoice)
    job = invoice.job
    Communication.objects.create(job=job, contact=job.primary_contact, channel=Communication.Channel.EMAIL,
                                 direction=Communication.Direction.OUT, sent_at=timezone.now(),
                                 body=f"Emailed the link to invoice {doc['number']} to {to}.\nSubject: {subject}\n\n{message}")
    return doc["link"]
