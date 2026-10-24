"""
Credit memos and refunds on customer invoices (accounting B1). Pure rules, no HTML; the screens are core/credit_views.py.

* A credit memo lowers an invoice's balance. It can be issued on a sent invoice, for no more than the invoice total less credits already issued.
  It may be larger than what is still owed: if the customer already paid, the invoice goes negative, meaning we owe them money back.
* A refund pays that overpayment back. It is recorded as a negative Payment on the invoice, no larger than what is owed back.
* Mistakes are voided, never deleted. Issuing, voiding and refunding are blocked in a locked month (core/books.py).
* Issuing and refunding need the credit memo permissions (owner and bookkeeper); the office can see them.
"""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from . import books
from .models import ChangeLog, CreditMemo, Invoice, Payment

REFUND_METHODS = (Payment.Method.CHECK, Payment.Method.ACH, Payment.Method.CARD, Payment.Method.CASH)


def _who(user):
    return (user.get_full_name() or user.get_username())[:150]


def _log(user, invoice, action, memo_text, label="Credit memo", model="creditmemo", obj=None):
    ChangeLog.objects.create(user=user, who=_who(user), action=action, model=model, label=label, object_id=(obj.pk if obj is not None else invoice.pk),
                             object_repr=(str(obj) if obj is not None else str(invoice))[:200], job=invoice.job,
                             changes=[{"field": "Note", "old": "", "new": memo_text}])


def creditable_cents(invoice):
    """Most that can still be credited: the invoice total less credits already issued."""
    return max(invoice.total_cents - invoice.credit_cents, 0)


def refundable_cents(invoice):
    """What the customer is owed back right now (the invoice's overpayment)."""
    return max(-invoice.balance_cents, 0)


def issue(user, invoice, *, amount_cents, issued_on, reason):
    if not user.has_perm("core.add_creditmemo"):
        raise PermissionDenied
    if invoice.status != Invoice.Status.SENT:
        raise ValidationError("Credits can only be issued on a sent invoice.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Say what the credit is for.")
    if amount_cents <= 0:
        raise ValidationError("The credit must be more than $0.")
    books.check_open(issued_on, "This credit")
    with transaction.atomic():
        inv = Invoice.objects.select_for_update().get(pk=invoice.pk)
        room = creditable_cents(inv)
        if amount_cents > room:
            raise ValidationError(f"That is more than the ${room / 100:,.2f} that can still be credited on this invoice.")
        memo = CreditMemo.objects.create(invoice=inv, amount_cents=amount_cents, issued_on=issued_on, reason=reason[:200], created_by=user)
        _log(user, inv, ChangeLog.Action.CREATED, f"Issued credit {memo.number} of ${amount_cents / 100:,.2f}: {reason[:200]}", obj=memo)
    return memo


def void(memo, user, reason):
    if not user.has_perm("core.change_creditmemo"):
        raise PermissionDenied
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Say why the credit is being voided.")
    if memo.status == CreditMemo.Status.VOID:
        raise ValidationError("This credit is already void.")
    books.check_open(memo.issued_on, "This credit")
    with transaction.atomic():
        memo.status = CreditMemo.Status.VOID
        memo.voided_at = timezone.now()
        memo.voided_by = user
        memo.void_reason = reason[:200]
        memo.save(update_fields=["status", "voided_at", "voided_by", "void_reason", "updated_at"])
        _log(user, memo.invoice, ChangeLog.Action.CHANGED, f"Voided credit {memo.number}: {reason[:200]}", obj=memo)
    return memo


def refund(user, invoice, *, amount_cents, method, paid_on, reference=""):
    """Pay back an overpayment. Recorded as a negative Payment. Returns the Payment."""
    if not user.has_perm("core.add_creditmemo"):
        raise PermissionDenied
    if method not in REFUND_METHODS:
        raise ValidationError("Choose how the money was paid back.")
    if amount_cents <= 0:
        raise ValidationError("The refund must be more than $0.")
    books.check_open(paid_on, "This refund")
    with transaction.atomic():
        inv = Invoice.objects.select_for_update().get(pk=invoice.pk)
        owed_back = refundable_cents(inv)
        if amount_cents > owed_back:
            raise ValidationError(f"That is more than the ${owed_back / 100:,.2f} owed back to this customer.")
        pay = Payment.objects.create(invoice=inv, method=method, amount_cents=-amount_cents, received_at=paid_on,
                                     reference=(("Refund " + (reference or "").strip()).strip())[:100], recorded_by=user)
        _log(user, inv, ChangeLog.Action.CREATED, f"Refunded ${amount_cents / 100:,.2f} by {pay.get_method_display().lower()} on {paid_on:%b %d, %Y}.",
             label="Refund", model="payment", obj=pay)
    return pay
