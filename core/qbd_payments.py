"""
QuickBooks Desktop: send Topside's customer payments as Receive Payments (r307).

Rules (same spirit as invoices, core/qbd_invoices.py):
  * Only through qbd.enqueue_write, so nothing happens unless an owner has switched "Allow changes to QuickBooks" on.
  * Only a payment on an invoice that is ALREADY in QuickBooks (it needs that invoice's QuickBooks id to be applied to it), for money in (refunds wait),
    with no card surcharge on it, that did not come from QuickBooks, and that was received on or after the start date the owner picks.
  * The money lands in Undeposited Funds (the account chosen on the settings page). Depositing it at the bank, and Stripe's fee, come with the payout step.
  * One QbdPaymentPush row per payment, so it can never be queued twice. After a refusal it can be sent again; after "the answer never came back" nobody can send it
    again until a person has looked in QuickBooks.

r373: a payment on an invoice that was brought in FROM QuickBooks (a report-file import, so Topside never learned QuickBooks' own id for it). Sending it is two steps,
run by the Web Connector one after the other, like updating a purchase order (core/qbd_order_updates.py):
  1. READ  the invoice from QuickBooks by its number (kind "invoice_find"). Nothing changes.
  2. CHECK that answer, then queue the Receive Payment. Refused, with the reason in words and nothing sent, when QuickBooks has no invoice or several with that number,
     the invoice is for another customer, it is paid already or has less left to pay than this payment, or it already carries a payment of exactly this amount
     (most likely this one, entered by hand: mark it so instead).
The look-up runs every time, never remembered, so the balance it checks is always fresh. Payments the QuickBooks import itself made are never sent (they are already there).
"""
import re
from decimal import Decimal
from xml.sax.saxutils import escape

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import invoices, qbd, qbd_invoices
from .models import Payment, QbdPaymentPush, QbdPush
from .qbo_import import IMPORTED_PAYMENT_REF

MAX_PER_SEND = 25
IMPORTED_REF = IMPORTED_PAYMENT_REF                                      # what core/qbo_import.py writes on the payments it brings in with an invoice
HCP_PREFIX = "HCP-"                                                      # Housecall Pro's invoices (core/hcp_docs.py): never in QuickBooks under that number
QB_REF_MAX = 11                                                          # QuickBooks Desktop's longest invoice number
FIND = "invoice_find"


def from_quickbooks(payment):
    """True for a payment that is in QuickBooks already because it came from there (pulled, or made by the invoice import)."""
    return payment.provider == "quickbooks" or (payment.reference or "") == IMPORTED_REF


def qb_number(invoice):
    """The invoice's own number in QuickBooks when it was brought in from there; '' for Topside's and Housecall Pro's invoices."""
    ref = (invoice.source_ref or "").strip()
    return "" if not ref or ref.startswith(HCP_PREFIX) else ref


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
    if from_quickbooks(payment):
        return "This payment came from QuickBooks."
    if since and payment.received_at < since and payment.amount_cents > 0 and not payment.fee_cents:
        return "Received before the start date."
    return _content_blocked(payment, lk)


def sent_invoice_id(payment):
    """QuickBooks' id for the invoice when Topside made it there; '' otherwise."""
    ip = _invoice_push(payment)
    return ip.txn_id if ip is not None and ip.outcome == QbdPush.Outcome.POSTED and ip.txn_id else ""


def _content_blocked(payment, lk):
    """The checks on the payment itself (not on an earlier send or the start date). Run again after the look-up, since the payment may have changed meanwhile."""
    if from_quickbooks(payment):
        return "This payment came from QuickBooks."
    if payment.amount_cents <= 0:
        return "Refunds are not sent yet."
    if payment.fee_cents:
        return "Has a card surcharge; those are not sent yet."
    if not sent_invoice_id(payment):
        num = qb_number(payment.invoice)
        if not num:
            return "The invoice is not in QuickBooks yet."
        if len(num) > QB_REF_MAX:
            return f'The invoice number from QuickBooks ("{num}") is too long for QuickBooks to look up. Enter this payment by hand, then mark it.'
    if qbd_invoices.matched_record(payment.invoice.job) is None:
        return "The job is not matched to a QuickBooks customer:job."
    if lk.undeposited_account_id is None:
        return "No Undeposited Funds account chosen on the QuickBooks settings page."
    return ""


def _money(cents):
    return f"{Decimal(cents) / 100:.2f}"


def body_for(payment, pk, lk, found=None):
    """The qbXML request. Element order is the order QuickBooks requires. `found` = (invoice TxnID, customer ListID, receivable account ListID) read from QuickBooks
    for an invoice that came from there; otherwise the invoice Topside made, the job's matched customer:job and the settings page's account."""
    inv = payment.invoice
    if found:
        txn, customer, ar_id = found
    else:
        txn, customer = sent_invoice_id(payment), qbd_invoices.matched_record(inv.job).list_id
        ar_id = lk.ar_account.list_id if lk.ar_account_id else ""
    ar = f"<ARAccountRef><ListID>{escape(ar_id)}</ListID></ARAccountRef>" if ar_id else ""
    ref = (payment.reference or "").strip()
    ref_xml = f"<RefNumber>{escape(ref)}</RefNumber>" if ref and len(ref) <= 20 and re.fullmatch(r"[A-Za-z0-9 #._-]+", ref) else ""
    on = f"QuickBooks invoice {qb_number(inv)}" if found else invoices.number(inv)
    memo = escape(f"Made by Topside: {payment.get_method_display()} payment on {on}" + (f" ({ref})" if ref else ""))[:4000]
    amt = _money(payment.amount_cents)
    return (f'<ReceivePaymentAddRq requestID="{pk}"><ReceivePaymentAdd><CustomerRef><ListID>{escape(customer)}</ListID></CustomerRef>{ar}'
            f"<TxnDate>{payment.received_at.isoformat()}</TxnDate>{ref_xml}<TotalAmount>{amt}</TotalAmount><Memo>{memo}</Memo>"
            f"<DepositToAccountRef><ListID>{escape(lk.undeposited_account.list_id)}</ListID></DepositToAccountRef>"
            f"<AppliedToTxnAdd><TxnID>{escape(txn)}</TxnID><PaymentAmount>{amt}</PaymentAmount></AppliedToTxnAdd>"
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
        if sent_invoice_id(payment):
            job = qbd.enqueue_write("payment_add", lambda pk: body_for(payment, pk, lk), user)
        else:                                                      # an invoice that came from QuickBooks: look it up by its number first
            job = qbd.enqueue_write(FIND, lambda pk: find_body(qb_number(payment.invoice), pk), user)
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
    if job.kind == FIND:                                           # only a read failed: nothing was made in QuickBooks
        QbdPaymentPush.objects.filter(job=job, outcome=QbdPush.Outcome.WAITING).update(outcome=QbdPush.Outcome.REFUSED, error=(message + " Nothing was sent.")[:500])
        return
    certain = (not was_sent) or message.startswith("QuickBooks said")
    QbdPaymentPush.objects.filter(job=job).exclude(outcome=QbdPush.Outcome.POSTED).update(
        outcome=QbdPush.Outcome.REFUSED if certain else QbdPush.Outcome.UNKNOWN, error=message[:500])


# ---- r373: an invoice that came from QuickBooks, looked up by its number -----------------------------------------------------------------------
def find_body(number, pk):
    return f'<InvoiceQueryRq requestID="{pk}"><RefNumber>{escape(number)}</RefNumber><IncludeLinkedTxns>true</IncludeLinkedTxns></InvoiceQueryRq>'


def _cents(text):
    try:
        return int((Decimal((text or "").strip()) * 100).quantize(Decimal(1)))
    except Exception:                                              # noqa: BLE001 - a missing or odd number in an answer
        return None


def _family(a, b):
    """The same customer, or one is a job under the other ("Smith" and "Smith:Roof")."""
    a, b = (a or "").strip().lower(), (b or "").strip().lower()
    return bool(a and b) and (a == b or a.startswith(b + ":") or b.startswith(a + ":"))


def evaluate(payment, rets, lk):
    """QuickBooks' answer to the look-up -> ('', (invoice TxnID, customer ListID, account ListID)) when the payment can go, or (the reason in words, None)."""
    num = qb_number(payment.invoice)
    hand = " Enter this payment by hand, then mark it as entered by hand."
    rets = [r for r in rets if (r.findtext("RefNumber", "") or "").strip() == num]
    if not rets:
        return f"QuickBooks has no invoice numbered {num}.", None
    if len(rets) > 1:
        return f"QuickBooks has {len(rets)} invoices numbered {num}, so Topside cannot tell which one." + hand, None
    ret = rets[0]
    rec = qbd_invoices.matched_record(payment.invoice.job)
    cust_id, cust_name = ret.findtext("CustomerRef/ListID", "") or "", ret.findtext("CustomerRef/FullName", "") or ""
    if not cust_id or (cust_id != rec.list_id and not _family(cust_name, rec.full_name)):
        return f'QuickBooks invoice {num} is for "{cust_name}", not this job\'s customer:job "{rec.full_name}".' + hand, None
    amount = payment.amount_cents
    balance = _cents(ret.findtext("BalanceRemaining", ""))
    if (ret.findtext("IsPaid", "") or "").strip().lower() == "true" or (balance is not None and balance <= 0):
        return f"QuickBooks shows invoice {num} as paid already. If this payment is the one there, mark it as entered by hand.", None
    if balance is not None and balance < amount:
        return f"Invoice {num} has only ${balance / 100:,.2f} left to pay in QuickBooks, less than this payment (${amount / 100:,.2f})." + hand, None
    for lt in ret.findall("LinkedTxn"):
        if (lt.findtext("TxnType", "") or "") == "ReceivePayment" and abs(_cents(lt.findtext("Amount", "")) or 0) == amount:
            when = lt.findtext("TxnDate", "") or "no date"
            return (f"QuickBooks already has a payment of ${amount / 100:,.2f} on invoice {num} ({when}). "
                    "If that is this payment, mark it as entered by hand; if it is another one, enter this one by hand."), None
    txn = ret.findtext("TxnID", "") or ""
    if not txn:
        return "QuickBooks answered without the invoice's id.", None
    ar_id = ret.findtext("ARAccountRef/ListID", "") or (lk.ar_account.list_id if lk.ar_account_id else "")
    return "", (txn, cust_id, ar_id)


def record_found(job, rs):
    """QuickBooks answered the look-up. Check it, then either stop with the reason (nothing sent) or queue the payment itself."""
    with transaction.atomic():
        push = QbdPaymentPush.objects.select_for_update().filter(job=job).first()
        if push is None or push.outcome != QbdPush.Outcome.WAITING:
            return
        lk = qbd.link()
        payment = Payment.objects.select_related("invoice", "invoice__job").get(pk=push.payment_id)
        why = _content_blocked(payment, lk)
        found = None
        if not why:
            why, found = evaluate(payment, list(rs.findall("InvoiceRet")), lk)
        if not why:
            try:
                push.job = qbd.enqueue_write("payment_add", lambda pk: body_for(payment, pk, lk, found), push.requested_by)
                push.amount_cents = payment.amount_cents
            except ValidationError as e:                           # changes were switched off in between
                why = " ".join(e.messages)
        if why:
            push.outcome, push.error = QbdPush.Outcome.REFUSED, f"Not sent: {why}"[:500]
        push.save()


def note(push):
    """A word on a push for the Payments page, beyond its outcome."""
    if push.outcome == QbdPush.Outcome.WAITING and push.job_id and push.job.kind == FIND:
        return f"Looking up invoice {qb_number(push.payment.invoice)} in QuickBooks first."
    return ""
