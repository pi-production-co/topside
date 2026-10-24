"""
Month-end reconciliation (accounting D3): check one account against its statement.

Pick the statement date and type what the statement says the account held at its start and end (a card that owes money is negative: owing $1,200 is -1200).
The lines available are the matched or entered ones, dated on or before the statement date, that no earlier reconciliation has taken. Tick the ones that
appear on the statement. It can be finished only when beginning balance plus the ticked lines equals the ending balance exactly. Finishing locks those
lines. The most recent finished reconciliation of an account can be reopened by the owner.
"""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from . import ledger
from .models import BankTransaction, ChangeLog, Reconciliation


def _who(user):
    return (user.get_full_name() or user.get_username())[:150]


def _log(user, action, rec, text):
    ChangeLog.objects.create(user=user, who=_who(user), action=action, model="reconciliation", label="Reconciliation", object_id=rec.pk, object_repr=str(rec)[:200],
                             changes=[{"field": "Note", "old": "", "new": text}])


def last_done(bank_account):
    return Reconciliation.objects.filter(bank_account=bank_account, status=Reconciliation.Status.DONE).order_by("-statement_date", "-id").first()


def suggested_beginning(bank_account):
    """The last finished statement's ending balance, or None for the first reconciliation of an account."""
    last = last_done(bank_account)
    return last.ending_cents if last else None


def start(user, bank_account, statement_date, ending_cents, beginning_cents=None):
    if not user.has_perm("core.add_reconciliation"):
        raise PermissionDenied
    if Reconciliation.objects.filter(bank_account=bank_account, status=Reconciliation.Status.OPEN).exists():
        raise ValidationError("There is already a reconciliation in progress for this account. Finish it or cancel it first.")
    prev = last_done(bank_account)
    if prev is not None:
        if statement_date <= prev.statement_date:
            raise ValidationError(f"The statement date must be after the last finished one ({prev.statement_date:%b %d, %Y}).")
        beginning_cents = prev.ending_cents                      # each statement starts where the last one ended
    elif beginning_cents is None:
        raise ValidationError("This is the first reconciliation for this account. Enter the balance at the start of the statement.")
    if statement_date > timezone.localdate():
        raise ValidationError("The statement date cannot be in the future.")
    with transaction.atomic():
        rec = Reconciliation.objects.create(bank_account=bank_account, statement_date=statement_date, beginning_cents=beginning_cents, ending_cents=ending_cents, created_by=user)
        _log(user, ChangeLog.Action.CREATED, rec, f"Started for the statement ending {statement_date:%b %d, %Y}.")
    return rec


def candidates(rec):
    """Lines that can be ticked: handled, not yet reconciled, dated on or before the statement date. Ignored lines never count."""
    return (BankTransaction.objects.filter(bank_account=rec.bank_account, status__in=[BankTransaction.Status.MATCHED, BankTransaction.Status.POSTED],
                                           reconciliation__isnull=True, date__lte=rec.statement_date).order_by("date", "id"))


def summary(rec, ticked_ids):
    """What the ticked lines add up to and how far from the statement that leaves things. difference 0 means it balances."""
    ids = [i for i in ticked_ids if i in set(candidates(rec).values_list("pk", flat=True))]
    total = candidates(rec).filter(pk__in=ids).aggregate(t=Sum("amount_cents"))["t"] or 0
    cleared = rec.beginning_cents + total
    return {"ids": ids, "total": total, "cleared": cleared, "difference": rec.ending_cents - cleared,
            "new_left": BankTransaction.objects.filter(bank_account=rec.bank_account, status=BankTransaction.Status.NEW, date__lte=rec.statement_date).count()}


def ledger_balance(rec):
    """What the ledger says the account holds at the statement date, in the account's sign (a card owing money is negative). Shown for comparison."""
    acct = rec.bank_account.account
    b = ledger.account_balance(acct, rec.statement_date)
    return b if acct.debit_normal else -b


def finish(user, rec, ticked_ids):
    if not user.has_perm("core.change_reconciliation"):
        raise PermissionDenied
    if rec.status != Reconciliation.Status.OPEN:
        raise ValidationError("This reconciliation is already finished.")
    s = summary(rec, ticked_ids)
    if s["difference"] != 0:
        raise ValidationError(f"It does not balance yet. The statement ends at ${rec.ending_cents / 100:,.2f}; your ticked lines come to ${s['cleared'] / 100:,.2f}, "
                              f"${abs(s['difference']) / 100:,.2f} {'short' if s['difference'] > 0 else 'over'}.")
    with transaction.atomic():
        BankTransaction.objects.filter(pk__in=s["ids"]).update(reconciliation=rec)
        rec.status, rec.completed_at, rec.completed_by = Reconciliation.Status.DONE, timezone.now(), user
        rec.save(update_fields=["status", "completed_at", "completed_by", "updated_at"])
        _log(user, ChangeLog.Action.CHANGED, rec, f"Finished with {len(s['ids'])} lines. Statement ending {rec.statement_date:%b %d, %Y}: ${rec.ending_cents / 100:,.2f}.")
    return rec


def cancel(user, rec):
    """Drop a reconciliation that is still in progress."""
    if not user.has_perm("core.change_reconciliation"):
        raise PermissionDenied
    if rec.status != Reconciliation.Status.OPEN:
        raise ValidationError("Only a reconciliation in progress can be cancelled.")
    with transaction.atomic():
        _log(user, ChangeLog.Action.CHANGED, rec, "Cancelled before it was finished.")
        rec.delete()


def reopen(user, rec):
    """Owner only: undo the latest finished reconciliation, freeing its lines."""
    if not user.has_perm("core.delete_reconciliation"):
        raise PermissionDenied
    if rec.status != Reconciliation.Status.DONE:
        raise ValidationError("This reconciliation is not finished.")
    if last_done(rec.bank_account).pk != rec.pk:
        raise ValidationError("Only the most recent finished reconciliation can be reopened. Reopen the later ones first.")
    with transaction.atomic():
        BankTransaction.objects.filter(reconciliation=rec).update(reconciliation=None)
        _log(user, ChangeLog.Action.CHANGED, rec, f"Reopened (was finished {rec.completed_at:%b %d, %Y}).")
        rec.status, rec.completed_at, rec.completed_by = Reconciliation.Status.OPEN, None, None
        rec.save(update_fields=["status", "completed_at", "completed_by", "updated_at"])
    return rec
