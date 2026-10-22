"""
Purchase orders, the supplier's half (r177): email the order to the supplier, and record what actually arrives.

Email: a branded copy of the printed PO (no prices, same as the print), sent from the company mail account with the company email as
the reply-to. Sending can also mark a draft as placed. The job gets a note and the order remembers when and to whom.

Receiving: a truck can bring only part of an order. Each delivery is an OrderReceipt with the quantity of each line that came.
While something is still to come the order is "Partly delivered" (and counts as open everywhere: the deliveries board, job health,
the crew-before-materials warning). When every line is in, it becomes Delivered. "Mark delivered" on its own still works and means
everything arrived. No HTML in here, so it can be unit-tested.
"""
import logging
from decimal import Decimal, InvalidOperation
from email.utils import formataddr, parseaddr

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone

from . import branding, deliveries, estimates, material_lists as ml_rules
from .models import MaterialOrder, Note, OrderReceipt, OrderReceiptLine

log = logging.getLogger(__name__)
RECEIVABLE = ("placed", "confirmed", "partial")


class OrderFlowError(Exception):
    """Something the office can fix; the message is shown as-is."""


def _q(x):
    return Decimal(x).quantize(Decimal("0.01"))


def _address(job):
    s = job.site
    return ", ".join(x for x in (s.address, s.city, " ".join(x for x in (s.state, s.zip_code) if x)) if x)


# ---- reading ------------------------------------------------------------------------------
def line_rows(order):
    """[{line, ordered, got, left}] for every line. An order marked delivered with no receipts counts as fully received."""
    got = {}
    for rl in OrderReceiptLine.objects.filter(receipt__order=order).values("order_line_id", "quantity"):
        got[rl["order_line_id"]] = got.get(rl["order_line_id"], Decimal(0)) + rl["quantity"]
    rows = []
    for ln in order.lines.all():
        g = got.get(ln.pk, Decimal(0))
        left = max(ln.quantity - g, Decimal(0))
        if order.status == "delivered" and not got:
            g, left = ln.quantity, Decimal(0)
        rows.append({"line": ln, "ordered": ln.quantity, "got": g, "left": left})
    return rows


def lines_left(order):
    return sum(1 for r in line_rows(order) if r["left"] > 0)


def parse_qty(raw):
    raw = (raw or "").strip()
    if not raw:
        return Decimal(0)
    try:
        q = Decimal(raw)
    except InvalidOperation:
        raise OrderFlowError(f"\"{raw}\" is not a quantity.")
    if q < 0 or q > 1000000:
        raise OrderFlowError("A quantity can't be negative.")
    return _q(q)


# ---- receiving ----------------------------------------------------------------------------
def _settle(order, user=None, when=None):
    """Set the order's status from what has arrived."""
    rows = line_rows(order)
    if rows and all(r["left"] <= 0 for r in rows):
        deliveries.mark_delivered(order, user, when)
    elif any(r["got"] > 0 for r in rows):
        order.status, order.delivered_at, order.delivered_by = "partial", None, None
        order.save(update_fields=["status", "delivered_at", "delivered_by", "updated_at"])
    return order


@transaction.atomic
def receive(order, quantities, user=None, note="", rest_date=None, on=None):
    """quantities: {order_line_id: Decimal}. Returns the receipt. Raises OrderFlowError."""
    order = MaterialOrder.objects.select_for_update().get(pk=order.pk)
    if order.status == "draft":
        raise OrderFlowError("This order is still a draft. Mark it placed first.")
    if order.status == "delivered":
        raise OrderFlowError("This order is already fully delivered.")
    rows = {r["line"].pk: r for r in line_rows(order)}
    picked = {k: v for k, v in quantities.items() if v and v > 0}
    if not picked:
        raise OrderFlowError("Type how many of at least one line arrived.")
    for lid, qty in picked.items():
        r = rows.get(lid)
        if r is None:
            raise OrderFlowError("A line on that form is not on this order. Refresh the page.")
        if qty > r["left"]:
            raise OrderFlowError(f"\"{r['line'].description}\": only {r['left'].normalize():f} still to come, not {qty.normalize():f}.")
    when = timezone.now()
    receipt = OrderReceipt.objects.create(order=order, received_on=on or timezone.localdate(), user=user if getattr(user, "pk", None) else None, note=" ".join((note or "").split())[:300])
    for lid, qty in picked.items():
        OrderReceiptLine.objects.create(receipt=receipt, order_line=rows[lid]["line"], quantity=qty)
    _settle(order, user, when)
    if order.status == "partial":
        if rest_date:
            order.delivery_date = rest_date
            order.save(update_fields=["delivery_date", "updated_at"])
    return receipt


def receive_all(order, user=None, note="", on=None):
    order = MaterialOrder.objects.get(pk=order.pk)
    left = {r["line"].pk: r["left"] for r in line_rows(order) if r["left"] > 0}
    if not left:
        raise OrderFlowError("Everything on this order has already arrived.")
    return receive(order, left, user, note, None, on)


@transaction.atomic
def undo_last(order):
    """Take back the newest delivery. The order goes back to what it was before it."""
    order = MaterialOrder.objects.select_for_update().get(pk=order.pk)
    last = order.receipts.order_by("-received_on", "-id").first()
    if last is None:
        raise OrderFlowError("There is no recorded delivery to undo.")
    last.delete()
    if order.receipts.exists():
        _settle(order)
    else:
        order.status = "confirmed" if order.confirmed_at else "placed"
        order.delivered_at, order.delivered_by = None, None
        order.save(update_fields=["status", "delivered_at", "delivered_by", "updated_at"])
    return order


# ---- emailing the supplier ---------------------------------------------------------------
def default_to(order):
    return (order.supplier.email or "").strip()


def default_subject(order, request=None):
    company = branding.site_title(request)
    return f"Purchase order {order.po_number or order.pk} from {company}"[:200]


def default_message(order, request=None):
    brand = branding.current(request)
    first = (order.supplier.contact_name or "").split(" ")[0] or "there"
    when = ""
    if order.delivery_date:
        when = f" We need it delivered {order.delivery_date:%A, %B} {order.delivery_date.day}" + (f", {order.delivery_window}" if order.delivery_window else "") + "."
    tail = f"\n\nQuestions? {'Call ' + brand.company_phone + ' or just ' if brand.company_phone else 'Just '}reply to this email. Please reply with your confirmation number and delivery date.\n\nThank you,\n{branding.site_title(request)}"
    return f"Hi {first},\n\nHere is purchase order {order.po_number or order.pk}.{when}{tail}"


def _context(order, message, request=None):
    job = order.job
    from .models import MaterialList
    ml = MaterialList.objects.filter(job=job).first()
    d = order.delivery_date
    deliver = (f"{d:%A, %B} {d.day}, {d.year}" + (f", {order.delivery_window}" if order.delivery_window else "")) if d else order.delivery_window
    return {"order": order, "company": branding.site_title(request), "message": message, "lines": list(order.lines.all()), "customer": job.primary_contact.name,
            "ship_to": order.delivery_address_override or _address(job), "job": job, "deliver": deliver, "ml": ml, "phone": branding.current(request).company_phone}


def _text(ctx):
    out = [ctx["message"].strip(), "", f"PURCHASE ORDER {ctx['order'].po_number}", f"Vendor: {ctx['order'].supplier.name}"]
    if ctx["order"].supplier.account_number:
        out.append(f"Account: {ctx['order'].supplier.account_number}")
    out += [f"Ship to: {ctx['customer']}, {ctx['ship_to']} (job {ctx['job'].job_number})", ""]
    out += [(f"  {ln.quantity.normalize():f} {ln.unit}".rstrip() + f" - {ln.description}") for ln in ctx["lines"]]
    out.append("")
    if ctx["deliver"]:
        out.append(f"Deliver: {ctx['deliver']}")
    if ctx["order"].delivery_note:
        out.append(f"Delivery note: {ctx['order'].delivery_note}")
    if ctx["ml"] and ctx["ml"].shingle_color:
        out.append(f"Shingle color: {ctx['ml'].shingle_color}")
    if ctx["ml"] and ctx["ml"].fixture_color:
        out.append(f"Fixture color: {ctx['ml'].fixture_color}")
    return "\n".join(out) + "\n"


def send_email(order, to, subject, message, user=None, mark_placed=True, request=None):
    """Email the PO. Raises OrderFlowError; nothing changes when it fails."""
    if not estimates.email_ready():
        raise OrderFlowError("Email is not set up yet. Ask whoever runs the CRM to add the mail settings, or print the order and send it yourself.")
    to = (to or "").strip()
    try:
        validate_email(to)
    except ValidationError:
        raise OrderFlowError("That doesn't look like an email address.")
    order = MaterialOrder.objects.select_related("job__primary_contact", "job__site", "supplier").get(pk=order.pk)
    if not order.lines.exists():
        raise OrderFlowError("This order has no lines.")
    subject = " ".join((subject or "").split())[:200] or default_subject(order, request)
    message = (message or "").strip() or default_message(order, request)
    ctx = _context(order, message, request)
    brand = branding.current(request)
    company = branding.site_title(request)
    _, addr = parseaddr(settings.DEFAULT_FROM_EMAIL)
    sender = formataddr((company, addr or settings.DEFAULT_FROM_EMAIL)) if company else (addr or settings.DEFAULT_FROM_EMAIL)
    msg = EmailMultiAlternatives(subject, _text(ctx), sender, [to], reply_to=[brand.company_email] if brand.company_email else None)
    msg.attach_alternative(render_to_string("core/order_email.html", {**ctx, "color": brand.primary_color or branding.STOCK_COLOR}), "text/html")
    try:
        msg.send()
    except Exception as exc:
        log.warning("PO email failed: %s", estimates.mail_error_detail(exc))
        raise OrderFlowError(f"The email could not be sent ({estimates.mail_error_detail(exc)}). Nothing was changed.") from exc
    now = timezone.now()
    order.emailed_at, order.emailed_to = now, to[:200]
    order.save(update_fields=["emailed_at", "emailed_to", "updated_at"])
    placed = False
    if mark_placed and order.status == "draft":
        ml_rules.set_status(order, "placed", user)
        placed = True
    Note.objects.create(job=order.job, author=user if getattr(user, "pk", None) else None,
                        body=f"Emailed purchase order {order.po_number or order.pk} to {order.supplier.name} ({to})." + (" Marked placed." if placed else ""))
    return placed
