"""
QuickBooks Desktop: send Subcontractor work orders as purchase orders (r336). Design: docs/DESIGN_QBD_SUBCONTRACTOR_POS.md. Same safety rules as Material orders (core/qbd_orders.py):

  * Only through qbd.enqueue_write, so nothing happens unless an owner has switched "Allow changes to QuickBooks" on.
  * Sent by hand from the Purchase orders page, by an owner. Never automatically.
  * One QbdSubOrderPush row per work order. After a refusal it can be sent again; after "the answer never came back" nobody can send it again until a person has looked in QuickBooks.
  * Vendor, customer:job and the labor item go by their QuickBooks ListID, never by name.
What a work order sends: a purchase order to the subcontractor's matched vendor, on the job's matched customer:job, with ONE labor line on the "subcontractor labor" item chosen on
the QuickBooks settings page. The line is squares x rate per square, or quantity 1 at the typed PO total when that total differs from squares x rate. The PO date is the day it is sent.
Special instructions (for the crew) stay in Topside. Topside never changes or closes the purchase order afterwards: the accountant's bill does that.
"""
import hashlib
import json
import logging
from decimal import Decimal
from xml.sax.saxutils import escape

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import po_numbers, qbd, qbd_invoices
from .models import QbdMatch, QbdPush, QbdSubOrderPush, SubWorkOrder
from .qbd_orders import MAX_PER_SEND, MAX_PO_NUMBER, _money, _qty  # noqa: F401  (MAX_PER_SEND is re-exported for the page)

log = logging.getLogger(__name__)

SENDABLE = (SubWorkOrder.Status.ACCEPTED, SubWorkOrder.Status.IN_PROGRESS, SubWorkOrder.Status.COMPLETE, SubWorkOrder.Status.PAID)   # an offer nobody has accepted is not a commitment yet


def matched_vendor(sub):
    m = QbdMatch.objects.filter(subcontractor=sub, confirmed=True, rejected=False, record__kind="vendor", record__active=True).select_related("record").first()
    return m.record if m else None


def total_cents(wo):
    """What the purchase order is for: the typed PO total when there is one, otherwise squares times rate."""
    return wo.po_total_cents if wo.po_total_cents is not None else wo.agreed_total_cents


def quantity_and_rate(wo):
    """-> (quantity, rate in cents, amount in cents). Squares at the rate per square when that adds up to the total; otherwise quantity 1 at the total, so the amount is always the printed one."""
    total = total_cents(wo)
    if wo.agreed_squares and wo.agreed_squares > 0 and wo.agreed_total_cents == total:
        return Decimal(wo.agreed_squares), int(wo.rate_per_square_cents), total
    return Decimal(1), total, total


def description(wo):
    """The line's text: the scope, then the typed breakdown and the install dates (not the crew's special instructions)."""
    parts = [(wo.scope or "Labor").strip()]
    parts += [ln.strip() for ln in (wo.po_breakdown or "").splitlines() if ln.strip()]
    if (wo.po_schedule or "").strip():
        parts.append(f"Install dates: {wo.po_schedule.strip()}")
    return "\n".join(parts)[:4000]


def fingerprint(wo, lk=None):
    lk = lk or qbd.link()
    item = lk.po_sub_item.list_id if lk.po_sub_item_id and lk.po_sub_item else ""
    qty, rate, amount = quantity_and_rate(wo)
    return hashlib.sha1("\n".join([str(wo.subcontractor_id), item, description(wo), f"{qty:.2f}", str(rate), str(amount)]).encode()).hexdigest()


def blocked(wo, since=None, lk=None):
    """Why this work order cannot be sent right now, in words for the office; '' when it can."""
    lk = lk or qbd.link()
    try:
        push = wo.qbd_push
    except QbdSubOrderPush.DoesNotExist:
        push = None
    if push is not None:
        if push.outcome == QbdPush.Outcome.POSTED:
            return "Already in QuickBooks."
        if push.outcome == QbdPush.Outcome.WAITING:
            return "On its way to QuickBooks."
        if push.outcome == QbdPush.Outcome.UNKNOWN:
            return "QuickBooks never confirmed this one. Look for it in QuickBooks first."
        if push.outcome == QbdPush.Outcome.MANUAL:
            return "Entered by hand in QuickBooks."
    if wo.status not in SENDABLE:
        return "Not accepted yet."
    if len(wo.po_number or "") > MAX_PO_NUMBER:
        return f"The PO number is longer than {MAX_PO_NUMBER} characters, which QuickBooks does not accept."
    if since and timezone.localdate(wo.created_at) < since:
        return "Made before the start date."
    if total_cents(wo) <= 0:
        return "The work order has no total (no squares and rate, and no PO total)."
    if matched_vendor(wo.subcontractor) is None:
        return f'The subcontractor "{wo.subcontractor.company}" is not matched to a QuickBooks vendor (QuickBooks > Match).'
    if qbd_invoices.matched_record(wo.job) is None:
        return "The job is not matched to a QuickBooks customer:job."
    if lk.po_sub_item is None or not lk.po_sub_item.active:
        return "No item is chosen for subcontractor labor on the QuickBooks settings page."
    return ""


def body_for(wo, pk, lk):
    """The qbXML request. Element order is the order QuickBooks requires."""
    vendor = matched_vendor(wo.subcontractor)
    customer = qbd_invoices.matched_record(wo.job)
    qty, rate, amount = quantity_and_rate(wo)
    memo = escape(f"Made by Topside: subcontractor work for job {wo.job.job_number}")
    line = (f"<PurchaseOrderLineAdd><ItemRef><ListID>{escape(lk.po_sub_item.list_id)}</ListID></ItemRef><Desc>{escape(description(wo))}</Desc><Quantity>{_qty(qty)}</Quantity>"
            f"<Rate>{_money(rate)}</Rate><Amount>{_money(amount)}</Amount><CustomerRef><ListID>{escape(customer.list_id)}</ListID></CustomerRef></PurchaseOrderLineAdd>")
    return (f'<PurchaseOrderAddRq requestID="{pk}"><PurchaseOrderAdd><VendorRef><ListID>{escape(vendor.list_id)}</ListID></VendorRef>'
            f"<TxnDate>{timezone.localdate().isoformat()}</TxnDate><RefNumber>{escape(wo.po_number)}</RefNumber><Memo>{memo}</Memo>{line}</PurchaseOrderAdd></PurchaseOrderAddRq>")


def send(wo, user=None, since=None):
    """Queue one work order. Raises ValidationError with a plain reason when it must not be sent."""
    lk = qbd.link()
    wo = SubWorkOrder.objects.select_related("job", "subcontractor").get(pk=wo.pk)                # fresh, so a stale copy cannot hide an earlier send
    why = blocked(wo, since, lk)
    if why:
        raise ValidationError(why)
    with transaction.atomic():
        if not wo.po_number:
            wo.po_number = po_numbers.claim()
            wo.save(update_fields=["po_number", "updated_at"])
        if len(wo.po_number) > MAX_PO_NUMBER:
            raise ValidationError(f"The PO number is longer than {MAX_PO_NUMBER} characters, which QuickBooks does not accept.")
        push, _ = QbdSubOrderPush.objects.select_for_update().get_or_create(work_order=wo)
        if push.outcome == QbdPush.Outcome.POSTED:
            raise ValidationError("Already in QuickBooks.")
        job = qbd.enqueue_write("sub_po_add", lambda pk: body_for(wo, pk, lk), user)
        push.job, push.outcome, push.error, push.requested_by = job, QbdPush.Outcome.WAITING, "", user
        push.amount_cents, push.ref_number, push.fingerprint = total_cents(wo), wo.po_number, fingerprint(wo, lk)
        push.save()
    return push


def reset(push, user=None):
    """After 'the answer never came back', a person has checked QuickBooks and the PO is not there: allow sending again."""
    if push.outcome not in (QbdPush.Outcome.UNKNOWN, QbdPush.Outcome.REFUSED):
        raise ValidationError("Only a send that did not happen can be reset.")
    push.delete()


def answer_lines(ret):
    out = []
    for ln in ret.findall("PurchaseOrderLineRet"):
        out.append({"id": ln.findtext("TxnLineID", "") or "", "item": ln.findtext("ItemRef/ListID", "") or "", "desc": (ln.findtext("Desc", "") or "")[:200],
                    "qty": ln.findtext("Quantity", "") or "", "rate": ln.findtext("Rate", "") or "", "amount": ln.findtext("Amount", "") or "",
                    "customer": ln.findtext("CustomerRef/ListID", "") or ""})
    return out


def record_answer(job, rs):
    """QuickBooks said yes to a PurchaseOrderAdd. Remember its id (and the EditSequence a later update would need)."""
    ret = next((e for e in rs if e.tag == "PurchaseOrderRet"), None)
    txn = ret.findtext("TxnID", "") if ret is not None else ""
    if not txn:
        raise qbd.QbdError("QuickBooks answered but did not say which purchase order it made.")
    QbdSubOrderPush.objects.filter(job=job).update(outcome=QbdPush.Outcome.POSTED, txn_id=txn[:40], edit_sequence=(ret.findtext("EditSequence", "") or "")[:40],
                                                   posted_at=timezone.now(), error="", ref_number=(ret.findtext("RefNumber", "") or "")[:20],
                                                   line_ids=json.dumps(answer_lines(ret)))


def record_failure(job, message, was_sent):
    """A write job failed. 'Refused' only when we are certain nothing was made."""
    certain = (not was_sent) or message.startswith("QuickBooks said")
    QbdSubOrderPush.objects.filter(job=job).exclude(outcome=QbdPush.Outcome.POSTED).update(
        outcome=QbdPush.Outcome.REFUSED if certain else QbdPush.Outcome.UNKNOWN, error=message[:500])


def status_text(wo):
    """One line for the work order's own page, or '' when it was never sent."""
    try:
        push = wo.qbd_push
    except QbdSubOrderPush.DoesNotExist:
        return ""
    if push.outcome == QbdPush.Outcome.POSTED:
        text = f"In QuickBooks as PO {push.ref_number or wo.po_number}, sent {push.posted_at:%b} {push.posted_at.day}."
        if push.fingerprint and push.fingerprint != fingerprint(wo):
            text += " Changed since it was sent: an owner can use Update in QuickBooks on the Purchase orders page, or update it there by hand."
        upd = push.updates.first()
        if upd is not None and upd.outcome == QbdPush.Outcome.WAITING:
            text += " An update is on its way to QuickBooks."
        return text
    if push.outcome == QbdPush.Outcome.WAITING:
        return "On its way to QuickBooks."
    if push.outcome == QbdPush.Outcome.REFUSED:
        return f"QuickBooks did not make it: {push.error}"
    if push.outcome == QbdPush.Outcome.MANUAL:
        return "Entered by hand in QuickBooks (marked on the Purchase orders page)."
    return "QuickBooks never confirmed this one. Look in QuickBooks before sending again."
