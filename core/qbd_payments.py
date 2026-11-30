"""
QuickBooks Desktop: send Topside's customer payments as Receive Payments (r307).

Rules (same spirit as invoices, core/qbd_invoices.py):
  * Only through qbd.enqueue_write, so nothing happens unless an owner has switched "Allow changes to QuickBooks" on.
  * Only a payment on an invoice that is ALREADY in QuickBooks (it needs that invoice's QuickBooks id to be applied to it), for money in (refunds wait),
    with no card surcharge on it, that did not come from QuickBooks, and that was received on or after the start date the owner picks.
  * The money lands in Undeposited Funds (the account chosen on the settings page). Depositing it at the bank, and Stripe's fee, come with the payout step.
  * One QbdPaymentPush row per payment, so it can never be queued twice. After a refusal it can be sent again; after "the answer never came back" nobody can send it
    again until a person has looked in QuickBooks.
"""
import re
from decimal import Decimal
from xml.sax.saxutils import escape

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import invoices, qbd, qbd_invoices
from .models import Payment, QbdPaymentPush, QbdPush

MAX_PER_SEND = 25


def _invoice_push(payment):
    try:
        return payment.invoice.qbd_push
    except QbdPush.DoesNotExist:
        return None


def blocked(payment, since=None, lk=None):
    """Why this payment cannot be sent right now, in words for the office; '' when it can."""
    lk = lk or qbd.link()
    try:
        push = payment.qbd_push
    except QbdPaymentPush.DoesNotExist:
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
    if payment.provider == "quickbooks":
        return "This payment came from QuickBooks."
    if payment.amount_cents <= 0:
        return "Refunds are not sent yet."
    if payment.fee_cents:
        return "Has a card surcharge; those are not sent yet."
    if since and payment.received_at < since:
        return "Received before the start date."
    ip = _invoice_push(payment)
    if ip is None or ip.outcome != QbdPush.Outcome.POSTED or not ip.txn_id:
        return "The invoice is not in QuickBooks yet."
    if qbd_invoices.matched_record(payment.invoice.job) is None:
        return "The job is not matched to a QuickBooks customer:job."
    if lk.undeposited_account_id is None:
        return "No Undeposited Funds account chosen on the QuickBooks settings page."
    return ""


def _money(cents):
    return f"{Decimal(cents) / 100:.2f}"


def body_for(payment, pk, lk):
    """The qbXML request. Element order is the order QuickBooks requires."""
    inv = payment.invoice
    rec = qbd_invoices.matched_record(inv.job)
    ip = _invoice_push(payment)
    ar = f"<ARAccountRef><ListID>{escape(lk.ar_account.list_id)}</ListID></ARAccountRef>" if lk.ar_account_id else ""
    ref = (payment.reference or "").strip()
    ref_xml = f"<RefNumber>{escape(ref)}</RefNumber>" if ref and len(ref) <= 20 and re.fullmatch(r"[A-Za-z0-9 #._-]+", ref) else ""
    memo = escape(f"Made by Topside: {payment.get_method_display()} payment on {invoices.number(inv)}" + (f" ({ref})" if ref else ""))[:4000]
    amt = _money(payment.amount_cents)
    return (f'<ReceivePaymentAddRq requestID="{pk}"><ReceivePaymentAdd><CustomerRef><ListID>{escape(rec.list_id)}</ListID></CustomerRef>{ar}'
            f"<TxnDate>{payment.received_at.isoformat()}</TxnDate>{ref_xml}<TotalAmount>{amt}</TotalAmount><Memo>{memo}</Memo>"
            f"<DepositToAccountRef><ListID>{escape(lk.undeposited_account.list_id)}</ListID></DepositToAccountRef>"
            f"<AppliedToTxnAdd><TxnID>{escape(ip.txn_id)}</TxnID><PaymentAmount>{amt}</PaymentAmount></AppliedToTxnAdd>"
            f"</ReceivePaymentAdd></ReceivePaymentAddRq>")


def send(payment, user=None, since=None):
    """Queue one payment. Raises ValidationError with a plain reason when it must not be sent."""
    lk = qbd.link()
    payment = Payment.objects.select_related("invoice", "invoice__job").get(pk=payment.pk)
    why = blocked(payment, since, lk)
    if why:
        raise ValidationError(why)
    with transaction.atomic():
        push, _ = QbdPaymentPush.objects.select_for_update().get_or_create(payment=payment)
        if push.outcome == QbdPush.Outcome.POSTED:
            raise ValidationError("Already in QuickBooks.")
        job = qbd.enqueue_write("payment_add", lambda pk: body_for(payment, pk, lk), user)
        push.job, push.outcome, push.error, push.amount_cents, push.requested_by = job, QbdPush.Outcome.WAITING, "", payment.amount_cents, user
        push.save()
    return push


def reset(push, user=None):
    if push.outcome not in (QbdPush.Outcome.UNKNOWN, QbdPush.Outcome.REFUSED):
        raise ValidationError("Only a send that did not happen can be reset.")
    push.delete()


def record_answer(job, rs):
    ret = next((e for e in rs if e.tag == "ReceivePaymentRet"), None)
    txn = ret.findtext("TxnID", "") if ret is not None else ""
    if not txn:
        raise qbd.QbdError("QuickBooks answered but did not say which payment it made.")
    QbdPaymentPush.objects.filter(job=job).update(outcome=QbdPush.Outcome.POSTED, txn_id=txn[:40], posted_at=timezone.now(), error="")


def record_failure(job, message, was_sent):
    certain = (not was_sent) or message.startswith("QuickBooks said")
    QbdPaymentPush.objects.filter(job=job).exclude(outcome=QbdPush.Outcome.POSTED).update(
        outcome=QbdPush.Outcome.REFUSED if certain else QbdPush.Outcome.UNKNOWN, error=message[:500])
