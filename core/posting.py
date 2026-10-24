"""
Automatic ledger postings and the switch that turns the ledger on (accounting C2). Rules for the entries themselves are in core/ledger.py.

* The ledger is OFF until the owner switches it on with a start date (enable()). Before that nothing posts and nothing here changes how Topside behaves.
* After that, anything dated on or after the start date posts the moment it is recorded, in the same step (so a refusal stops the whole thing):
    - a bill:               debit each line's expense account (tagged with the job), credit Accounts payable        key bill:<id>
    - a payment on a bill:  debit Accounts payable, credit the bank account                                         key billpay:<id>
  Voiding either one posts the mirror entry. Everything dated before the start date stays out of the ledger (opening balances bring it in, phase F).
* A payment dated on or after the start date for a bill dated before it still posts; it simply shows as a debit to payables until the opening
  balances are entered.
* Card payments also go to the bank account for now. Credit-card accounts arrive with bank and card statement import (phase D).
"""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from . import books, ledger
from .models import Account, AccountMap, BillPayment, BrandSettings, ChangeLog, ExpenseAccount, JournalEntry

REQUIRED_ROLES = ("receivable", "payable", "income", "bank")


def start():
    b = BrandSettings.objects.filter(pk=1).first()
    return b.ledger_start if b else None


def is_on():
    return start() is not None


def active_for(day):
    s = start()
    return s is not None and day >= s


def _role(role):
    m = AccountMap.objects.filter(role=role).select_related("account").first()
    if m is None:
        raise ValidationError("The ledger accounts are not all chosen yet (Accounting > Chart of accounts).")
    return m.account


def _ledger_account(expense_account):
    acct = expense_account.ledger_account
    if acct is None:
        raise ValidationError(f"The expense account {expense_account.name} is not linked to a ledger account yet (Accounting > Chart of accounts).")
    return acct


# ---- bills ------------------------------------------------------------------------------------------------------
def post_bill(bill, user):
    """Called inside the transaction that creates the bill. Does nothing when the ledger is off or the bill predates it."""
    if not active_for(bill.bill_date):
        return None
    payable = _role("payable")
    lines = [{"account": _ledger_account(ln.account), "debit": ln.amount_cents, "memo": ln.description or ln.account.name, "job": ln.job}
             for ln in bill.lines.select_related("account", "job")]
    total = sum(x["debit"] for x in lines)
    lines.append({"account": payable, "credit": total, "memo": bill.vendor_name})
    return ledger.post(bill.bill_date, lines, memo=f"{bill}", source=JournalEntry.Source.BILL, source_key=f"bill:{bill.pk}", user=user)


def void_bill(bill, user):
    return ledger.reverse_source(f"bill:{bill.pk}", user, date=bill.bill_date, reason=bill.void_reason)


def post_bill_payment(pay, user):
    if not active_for(pay.paid_on):
        return None
    lines = [{"account": _role("payable"), "debit": pay.amount_cents, "memo": pay.bill.vendor_name},
             {"account": _role("bank"), "credit": pay.amount_cents, "memo": f"{pay.get_method_display()} {pay.reference}".strip()}]
    return ledger.post(pay.paid_on, lines, memo=f"Payment on {pay.bill}", source=JournalEntry.Source.BILL_PAYMENT, source_key=f"billpay:{pay.pk}", user=user)


def void_bill_payment(pay, user):
    return ledger.reverse_source(f"billpay:{pay.pk}", user, date=pay.paid_on, reason=pay.void_reason)


# ---- switching on -----------------------------------------------------------------------------------------------
def problems(day=None):
    """Plain-language list of what still blocks switching the ledger on."""
    out = []
    have = {m.role for m in AccountMap.objects.all()}
    names = dict(AccountMap.Role.choices)
    out += [f"Choose the account for: {names[r]}." for r in REQUIRED_ROLES if r not in have]
    unlinked = list(ExpenseAccount.objects.filter(active=True, ledger_account__isnull=True).values_list("name", flat=True))
    if unlinked:
        out.append(f"{len(unlinked)} expense account{'s are' if len(unlinked) != 1 else ' is'} not linked to a ledger account yet: " + ", ".join(unlinked[:6]) + ("..." if len(unlinked) > 6 else "") + ".")
    if day is not None:
        locked = books.locked_through()
        if locked and day <= locked:
            out.append(f"The start date must be after the month lock ({locked:%b %d, %Y}).")
    return out


def enable(day, user):
    """Switch the ledger on from `day` and post everything already recorded on or after it. Owner only, once, and it cannot be switched off."""
    from .models import Bill
    if not user.has_perm("core.delete_account"):
        raise PermissionDenied
    if is_on():
        raise ValidationError("The ledger is already on.")
    from django.utils import timezone
    if day > timezone.localdate():
        raise ValidationError("The start date cannot be in the future.")
    todo = problems(day)
    if todo:
        raise ValidationError(" ".join(todo))
    with transaction.atomic():
        brand, _ = BrandSettings.objects.get_or_create(pk=1)
        brand.ledger_start = day
        brand.save(update_fields=["ledger_start", "updated_at"])
        n_bills = n_pays = 0
        for bill in Bill.objects.filter(status=Bill.Status.OPEN, bill_date__gte=day).order_by("bill_date", "id"):
            if post_bill(bill, user):
                n_bills += 1
        for pay in BillPayment.objects.filter(status=BillPayment.Status.OK, paid_on__gte=day).select_related("bill").order_by("paid_on", "id"):
            if post_bill_payment(pay, user):
                n_pays += 1
        ChangeLog.objects.create(user=user, who=(user.get_full_name() or user.get_username())[:150], action=ChangeLog.Action.CHANGED, model="books", label="Ledger",
                                 object_id=1, object_repr=f"Ledger on from {day.isoformat()}",
                                 changes=[{"field": "Ledger start", "old": "off", "new": day.isoformat()},
                                          {"field": "Posted", "old": "", "new": f"{n_bills} bills, {n_pays} payments"}])
    return {"bills": n_bills, "payments": n_pays}
