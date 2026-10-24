"""
Month close (accounting F1): the checklist that stands between "the month is over" and "the month is locked".

Closing a month locks the books through its last day (core/books.py), so nothing dated in it can be added, changed or voided, and records who did it.
Months close in order, one at a time. Hard checks must pass; soft checks (a statement not reconciled to the month's end, drafts waiting) can be
acknowledged. The accountant then signs the month off. The owner can reopen the latest closed month.
"""
from datetime import date, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from . import books, financials, ledger, ledger_check, posting, reconcile
from .models import BankAccount, BankTransaction, ChangeLog, Invoice, MonthClose


def _who(user):
    return (user.get_full_name() or user.get_username())[:150]


def _log(user, rec, text):
    ChangeLog.objects.create(user=user, who=_who(user), action=ChangeLog.Action.CHANGED, model="monthclose", label="Month close", object_id=rec.pk, object_repr=str(rec)[:200],
                             changes=[{"field": "Note", "old": "", "new": text}])


def months(n=14):
    """The last n finished months, newest first: {end, label, closed, record}."""
    locked = books.locked_through()
    recs = {m.month_end: m for m in MonthClose.objects.all()}
    out = []
    for end in books.past_month_ends(n):
        out.append({"end": end, "label": end.strftime("%B %Y"), "closed": bool(locked and end <= locked), "record": recs.get(end)})
    return out


def next_to_close():
    """The month a close would lock next: the first finished month after the current lock (or the ledger's first month). None when nothing is ready."""
    locked = books.locked_through()
    s = posting.start()
    if s is None:
        return None
    first = books.month_end(s) if locked is None else books.month_end(locked + timedelta(days=1))
    return first if first in set(books.past_month_ends(120)) else None


def checks(end):
    """[{key, label, ok, hard, detail}] for closing the month ending `end`."""
    s = posting.start()
    out = []

    def add(key, label, ok, hard, detail=""):
        out.append({"key": key, "label": label, "ok": ok, "hard": hard, "detail": detail})

    add("ledger_on", "The ledger is on and has started by the end of this month", s is not None and s <= end, True,
        "" if s and s <= end else "The ledger starts after this month. Nothing to close yet.")
    if s is None or s > end:
        return out
    tb = ledger.trial_balance(end)
    add("balanced", "The trial balance is balanced", tb["balanced"], True, "" if tb["balanced"] else f"Debits {financials.money(tb['debit_total'])}, credits {financials.money(tb['credit_total'])}.")
    diffs = ledger_check.run()["differences"]
    add("ledger_check", "The ledger agrees with the bills, invoices, payments and credits", not diffs, True, f"{len(diffs)} difference{'s' if len(diffs) != 1 else ''}. See Ledger check." if diffs else "")
    pending = BankTransaction.objects.filter(status=BankTransaction.Status.NEW, date__lte=end, bank_account__active=True).count()
    add("bank_review", "Every bank line dated this month or earlier has been reviewed", pending == 0, True, f"{pending} line{'s' if pending != 1 else ''} still need review." if pending else "")
    for ba in BankAccount.objects.filter(active=True):
        if not ba.transactions.exists():
            continue
        last = reconcile.last_done(ba)
        ok = bool(last and last.statement_date >= end)
        add(f"rec_{ba.pk}", f"{ba.name} is reconciled through {end:%b %d}", ok, False,
            "" if ok else (f"Last reconciled through {last.statement_date:%b %d, %Y}." if last else "Never reconciled."))
    drafts = Invoice.objects.filter(status=Invoice.Status.DRAFT).count()
    add("drafts", "No draft invoices are waiting to be sent", drafts == 0, False, f"{drafts} draft invoice{'s' if drafts != 1 else ''}. Anything sent later posts in a later month." if drafts else "")
    return out


def close(user, end, acknowledged=False, note=""):
    if not user.has_perm("core.add_monthclose"):
        raise PermissionDenied
    want = next_to_close()
    if want is None or end != want:
        raise ValidationError("Months close in order. " + (f"The next one to close is {want:%B %Y}." if want else "There is no finished month ready to close."))
    result = checks(end)
    bad = [c for c in result if c["hard"] and not c["ok"]]
    if bad:
        raise ValidationError("This month cannot be closed yet: " + "; ".join(c["label"].lower() for c in bad) + ".")
    soft = [c for c in result if not c["hard"] and not c["ok"]]
    if soft and not acknowledged:
        raise ValidationError("Tick the box to say you have looked at the warnings, or fix them first.")
    with transaction.atomic():
        books.set_lock(end, user)
        rec, _ = MonthClose.objects.update_or_create(month_end=end, defaults={"closed_by": user, "closed_at": timezone.now(), "signed_off_by": None, "signed_off_at": None,
                                                                              "signoff_note": "", "note": (note or ("Acknowledged: " + "; ".join(c["label"] for c in soft) if soft else ""))[:300]})
        _log(user, rec, f"Closed {end:%B %Y}." + (f" Warnings acknowledged: {len(soft)}." if soft else ""))
    return rec


def reopen(user, end):
    """Owner only: take the lock back off the latest closed month. Removes its record, including any sign-off."""
    if not user.has_perm("core.delete_monthclose"):
        raise PermissionDenied
    locked = books.locked_through()
    if locked != end:
        raise ValidationError("Only the most recently closed month can be reopened.")
    prev = books.month_end(end.replace(day=1) - timedelta(days=1))
    rec = MonthClose.objects.filter(month_end=end).first()
    with transaction.atomic():
        books.set_lock(prev, user)
        if rec:
            _log(user, rec, f"Reopened {end:%B %Y}." + (" Its accountant sign-off was removed." if rec.signed_off_at else ""))
            rec.delete()


def sign_off(user, end, note=""):
    if not user.has_perm("core.change_monthclose"):
        raise PermissionDenied
    locked = books.locked_through()
    if not (locked and end <= locked):
        raise ValidationError("Only a closed month can be signed off.")
    rec, _ = MonthClose.objects.get_or_create(month_end=end)
    if rec.signed_off_at:
        raise ValidationError("This month is already signed off.")
    with transaction.atomic():
        rec.signed_off_by, rec.signed_off_at, rec.signoff_note = user, timezone.now(), (note or "")[:300]
        rec.save(update_fields=["signed_off_by", "signed_off_at", "signoff_note", "updated_at"])
        _log(user, rec, f"Signed off {end:%B %Y}." + (f" {note[:200]}" if note else ""))
    return rec
