"""
QuickBooks Desktop: send Topside's deposit and final invoices (r298).

The first thing Topside writes to QuickBooks. Rules:
  * Only through qbd.enqueue_write, so nothing happens unless an owner has switched "Allow changes to QuickBooks" on.
  * Only deposit and final invoices that were sent from Topside, have no sales tax, and sit on a job that is matched (confirmed) to a QuickBooks customer:job.
  * Never an invoice that came from QuickBooks, and never one sent before the "since" date the owner picks, so old history is not re-sent.
  * One QbdPush row per invoice. After a refusal it can be sent again; after "the answer never came back" nobody can send it again until a person has looked in QuickBooks.
  * The customer, the item and the receivable account are sent by their QuickBooks ListID (the records picked on the settings page), never by name.
"""
from decimal import Decimal
from xml.sax.saxutils import escape

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import invoices, qbd
from .models import Invoice, QbdMatch, QbdPush

KINDS = (Invoice.Kind.DEPOSIT, Invoice.Kind.FINAL)
MAX_PER_SEND = 25


def matched_record(job):
    m = QbdMatch.objects.filter(job=job, confirmed=True, rejected=False, record__kind="customer", record__active=True).select_related("record").first()
    return m.record if m else None


def sent_day(invoice):
    return timezone.localdate(invoice.sent_at) if invoice.sent_at else timezone.localdate(invoice.created_at)


def blocked(invoice, since=None, lk=None):
    """Why this invoice cannot be sent right now, in words for the office; '' when it can."""
    lk = lk or qbd.link()
    try:
        push = invoice.qbd_push
    except QbdPush.DoesNotExist:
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
    if invoice.status != Invoice.Status.SENT:
        return "Not sent to the customer yet." if invoice.status == Invoice.Status.DRAFT else "Voided."
    if invoice.kind not in KINDS:
        return f"{invoice.get_kind_display()} invoices are not sent yet."
    if invoice.source_ref or invoice.qbo_id:
        return "This invoice came from QuickBooks."
    if Decimal(invoice.tax_rate) != 0:
        return "Has sales tax; only tax-free invoices are sent for now."
    if invoice.total_cents <= 0 or not invoice.lines.exists():
        return "Nothing to bill."
    if since and sent_day(invoice) < since:
        return "Sent before the start date."
    if matched_record(invoice.job) is None:
        return "The job is not matched to a QuickBooks customer:job."
    if lk.invoice_item_id is None:
        return "No invoice item chosen on the QuickBooks settings page."
    if invoice.kind == Invoice.Kind.DEPOSIT and lk.deposit_item_id is None and lk.invoice_item_id is None:
        return "No item chosen for deposits."
    return ""


def item_for(invoice, lk):
    return (lk.deposit_item if invoice.kind == Invoice.Kind.DEPOSIT and lk.deposit_item_id else lk.invoice_item)


def _money(cents):
    return f"{Decimal(cents) / 100:.2f}"


def _lines_xml(invoice, item):
    out = []
    for ln in invoice.lines.all().order_by("pk"):
        qty = Decimal(ln.quantity)
        exact = qty > 0 and (qty * ln.unit_price_cents).quantize(Decimal(1)) == ln.total_cents
        body = f'<ItemRef><ListID>{escape(item.list_id)}</ListID></ItemRef><Desc>{escape((ln.description or "Work")[:4000])}</Desc>'
        if exact:
            body += f"<Quantity>{qty.normalize():f}</Quantity><Rate>{_money(ln.unit_price_cents)}</Rate>"
        body += f"<Amount>{_money(ln.total_cents)}</Amount>"
        out.append(f"<InvoiceLineAdd>{body}</InvoiceLineAdd>")
    return "".join(out)


def body_for(invoice, pk, lk):
    """The qbXML request. Element order is the order QuickBooks requires."""
    rec = matched_record(invoice.job)
    item = item_for(invoice, lk)
    ar = f"<ARAccountRef><ListID>{escape(lk.ar_account.list_id)}</ListID></ARAccountRef>" if lk.ar_account_id else ""
    due = f"<DueDate>{invoice.due_date.isoformat()}</DueDate>" if invoice.due_date else ""
    memo = escape(f"Made by Topside: {invoice.get_kind_display()} invoice {invoices.number(invoice)}")
    return (f'<InvoiceAddRq requestID="{pk}"><InvoiceAdd><CustomerRef><ListID>{escape(rec.list_id)}</ListID></CustomerRef>{ar}'
            f"<TxnDate>{sent_day(invoice).isoformat()}</TxnDate><RefNumber>{escape(invoices.number(invoice))}</RefNumber>{due}<Memo>{memo}</Memo>"
            f"{_lines_xml(invoice, item)}</InvoiceAdd></InvoiceAddRq>")


def send(invoice, user=None, since=None):
    """Queue one invoice. Raises ValidationError with a plain reason when it must not be sent."""
    lk = qbd.link()
    invoice = Invoice.objects.select_related("job", "job__primary_contact").get(pk=invoice.pk)           # fresh, so a stale copy cannot hide an earlier send
    why = blocked(invoice, since, lk)
    if why:
        raise ValidationError(why)
    with transaction.atomic():
        push, _ = QbdPush.objects.select_for_update().get_or_create(invoice=invoice)
        if push.outcome == QbdPush.Outcome.POSTED:
            raise ValidationError("Already in QuickBooks.")
        job = qbd.enqueue_write("invoice_add", lambda pk: body_for(invoice, pk, lk), user)
        push.job, push.outcome, push.error, push.amount_cents, push.requested_by = job, QbdPush.Outcome.WAITING, "", invoice.total_cents, user
        push.ref_number = invoices.number(invoice)
        push.save()
    return push


def reset(push, user=None):
    """After 'the answer never came back', a person has checked QuickBooks and the invoice is not there: allow sending again."""
    if push.outcome not in (QbdPush.Outcome.UNKNOWN, QbdPush.Outcome.REFUSED):
        raise ValidationError("Only a send that did not happen can be reset.")
    push.delete()


def record_answer(job, rs):
    """QuickBooks said yes to an InvoiceAdd. Remember its id."""
    ret = next((e for e in rs if e.tag == "InvoiceRet"), None)
    txn = ret.findtext("TxnID", "") if ret is not None else ""
    if not txn:
        raise qbd.QbdError("QuickBooks answered but did not say which invoice it made.")
    QbdPush.objects.filter(job=job).update(outcome=QbdPush.Outcome.POSTED, txn_id=txn[:40], posted_at=timezone.now(), error="",
                                           ref_number=(ret.findtext("RefNumber", "") or "")[:20])


def record_failure(job, message, was_sent):
    """A write job failed. 'Refused' only when we are certain nothing was made."""
    certain = (not was_sent) or message.startswith("QuickBooks said")
    QbdPush.objects.filter(job=job).exclude(outcome=QbdPush.Outcome.POSTED).update(
        outcome=QbdPush.Outcome.REFUSED if certain else QbdPush.Outcome.UNKNOWN, error=message[:500])
