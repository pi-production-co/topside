"""
Automatic ledger postings and the switch that turns the ledger on (accounting C2). Rules for the entries themselves are in core/ledger.py.

* The ledger is OFF until the owner switches it on with a start date (enable()). Before that nothing posts and nothing here changes how Topside behaves.
* After that, anything dated on or after the start date posts the moment it is recorded, in the same step (so a refusal stops the whole thing):
    - a bill:               debit each line's expense account (tagged with the job), credit Accounts payable        key bill:<id>
    - a payment on a bill:  debit Accounts payable, credit the bank account                                         key billpay:<id>
  Voiding either one posts the mirror entry. Everything dated before the start date stays out of the ledger (opening balances bring it in, phase F).
* A payment dated on or after the start date for a bill dated before it still posts; it simply shows as a debit to payables until the opening
  balances are entered.
* Customer side (C3) works by sync, not by hooking every screen: whenever an invoice, a customer payment or a credit memo is saved (or a payment deleted),
  core/apps.py calls sync_invoice / sync_payment / sync_credit. Each works out what the ledger SHOULD hold for that record, compares it with what its
  earlier entries already hold, and posts only the difference as a new entry (keys invoice:<id>:1, :2...). So sending, editing, voiding, imports and the
  online payment page all land in the ledger the same way, and nothing is ever edited in place:
    - a sent invoice:      debit Accounts receivable (total), credit Sales income (the part before tax; all of it when no Sales tax account is chosen) and Sales tax payable    dated when sent
    - a customer payment:  debit the bank (amount + any card fee), credit Accounts receivable (amount) and Sales income (the card fee). A refund is a negative payment, so it flips.
    - a credit memo:       debit Sales income, credit Accounts receivable.
  Records dated before the ledger start are left out. A change that falls in a locked month is posted on today's date instead, noted in the entry, so
  the ledger never disagrees with the records.
* Card payments also go to the bank account for now. Credit-card accounts arrive with bank and card statement import (phase D).
"""
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from . import books, ledger
from .models import Account, AccountMap, BillPayment, BrandSettings, ChangeLog, ExpenseAccount, JournalEntry, JournalLine

REQUIRED_ROLES = ("receivable", "payable", "income", "bank")


def start():
    if not getattr(settings, "ACCOUNTING_SUITE", True):
        return None                         # accounting suite switched off (core/accounting_switch.py): nothing posts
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
        n_bills = n_pays = n_inv = n_cust = n_cred = 0
        for bill in Bill.objects.filter(status=Bill.Status.OPEN, bill_date__gte=day).order_by("bill_date", "id"):
            if post_bill(bill, user):
                n_bills += 1
        for pay in BillPayment.objects.filter(status=BillPayment.Status.OK, paid_on__gte=day).select_related("bill").order_by("paid_on", "id"):
            if post_bill_payment(pay, user):
                n_pays += 1
        from .models import CreditMemo, Invoice, Payment
        for inv in Invoice.objects.filter(status=Invoice.Status.SENT).select_related("job").order_by("sent_at", "id"):
            if sync_invoice(inv, user):
                n_inv += 1
        for pay in Payment.objects.filter(received_at__gte=day).select_related("invoice__job").order_by("received_at", "id"):
            if sync_payment(pay, user):
                n_cust += 1
        for cm in CreditMemo.objects.filter(status=CreditMemo.Status.OK, issued_on__gte=day).select_related("invoice__job").order_by("issued_on", "id"):
            if sync_credit(cm, user):
                n_cred += 1
        ChangeLog.objects.create(user=user, who=(user.get_full_name() or user.get_username())[:150], action=ChangeLog.Action.CHANGED, model="books", label="Ledger",
                                 object_id=1, object_repr=f"Ledger on from {day.isoformat()}",
                                 changes=[{"field": "Ledger start", "old": "off", "new": day.isoformat()},
                                          {"field": "Posted", "old": "", "new": f"{n_bills} bills, {n_pays} bill payments, {n_inv} invoices, {n_cust} customer payments, {n_cred} credits"}])
    return {"bills": n_bills, "payments": n_pays, "invoices": n_inv, "customer_payments": n_cust, "credits": n_cred}


# ---- customer side: invoices, payments, credits -----------------------------------------------------------------
def _open_date(day):
    """The record's own date when that month is open, otherwise today."""
    return (day, "") if not books.is_locked(day) else (timezone.localdate(), f" (dated {day:%b %d, %Y}, which is locked)")


def _sync(prefix, desired, day, memo, source, job, user):
    """Post whatever it takes to make the entries under `prefix` hold `desired` ({Account: net debit cents}). Returns the entry or None."""
    keys = JournalEntry.objects.filter(source_key__startswith=prefix + ":")
    posted = {r["account"]: (r["d"] or 0) - (r["c"] or 0)
              for r in JournalLine.objects.filter(entry__in=keys).values("account").annotate(d=Sum("debit_cents"), c=Sum("credit_cents"))}
    want = {a.pk: (a, v) for a, v in desired.items()}
    lines = []
    for pk in set(posted) | set(want):
        delta = want.get(pk, (None, 0))[1] - posted.get(pk, 0)
        if delta:
            acct = want[pk][0] if pk in want else Account.objects.get(pk=pk)
            lines.append({"account": acct, "debit": delta if delta > 0 else 0, "credit": -delta if delta < 0 else 0, "job": job})
    if not lines:
        return None
    when, note = _open_date(day)
    return ledger.post(when, lines, memo=memo + note, source=source, source_key=f"{prefix}:{keys.count() + 1}", user=user, allow_inactive=True)


def _user(user):
    if user is not None:
        return user
    from . import changelog
    req = getattr(changelog._state, "request", None)
    u = getattr(req, "user", None)
    return u if getattr(u, "is_authenticated", False) else None


def sync_invoice(invoice, user=None):
    """Bring the ledger in line with this invoice (see the module notes)."""
    s = start()
    if s is None:
        return None
    desired, day = {}, timezone.localdate(invoice.sent_at or invoice.created_at)
    if invoice.status == invoice.Status.SENT and day >= s:
        total, sub = invoice.total_cents, invoice.subtotal_cents
        tax = total - sub
        if total:
            desired[_role("receivable")] = total
            tax_map = AccountMap.objects.filter(role="tax").select_related("account").first()
            income = _role("income")
            if tax and tax_map:
                desired[tax_map.account] = -tax
                desired[income] = desired.get(income, 0) - sub
            else:
                desired[income] = desired.get(income, 0) - total
    return _sync(f"invoice:{invoice.pk}", desired, day, f"{invoice}", JournalEntry.Source.INVOICE, invoice.job, _user(user))


def sync_payment(payment, user=None, *, deleted=False):
    s = start()
    if s is None:
        return None
    desired = {}
    if not deleted and payment.received_at >= s and (payment.amount_cents or payment.fee_cents):
        desired[_role("bank")] = payment.amount_cents + payment.fee_cents
        desired[_role("receivable")] = -payment.amount_cents
        if payment.fee_cents:
            income = _role("income")
            desired[income] = desired.get(income, 0) - payment.fee_cents
    desired = {a: v for a, v in desired.items() if v}
    kind = "Refund" if payment.amount_cents < 0 else "Payment"
    return _sync(f"payment:{payment.pk}", desired, payment.received_at, f"{kind} on {payment.invoice}", JournalEntry.Source.PAYMENT, payment.invoice.job, _user(user))


def sync_credit(memo, user=None):
    s = start()
    if s is None:
        return None
    desired = {}
    if memo.status == memo.Status.OK and memo.issued_on >= s:
        desired = {_role("income"): memo.amount_cents, _role("receivable"): -memo.amount_cents}
    return _sync(f"credit:{memo.pk}", desired, memo.issued_on, f"Credit {memo.number} on {memo.invoice}", JournalEntry.Source.CREDIT, memo.invoice.job, _user(user))


def sync_invoice_gone(invoice_pk, job, day):
    """An invoice row was deleted: take its entries back out."""
    if start() is None:
        return None
    return _sync(f"invoice:{invoice_pk}", {}, day, f"Invoice #{invoice_pk} deleted", JournalEntry.Source.INVOICE, job, _user(None))


# ---- manual journal entries (C4) --------------------------------------------------------------------------------
def _control_ids():
    return set(AccountMap.objects.filter(role__in=("receivable", "payable")).values_list("account_id", flat=True))


def _log_entry(user, action, entry, text):
    ChangeLog.objects.create(user=user, who=(user.get_full_name() or user.get_username())[:150], action=action, model="journalentry", label="Journal entry",
                             object_id=entry.pk, object_repr=f"{entry.number} {entry.memo}"[:200], changes=[{"field": "Note", "old": "", "new": text}])


def post_manual(user, day, memo, lines):
    """A hand-made entry (an accountant's adjustment, a correction). lines as for ledger.post. Needs the ledger on, a date on or after its start, and a
    memo. It cannot use Accounts payable or Accounts receivable: those move only with bills, invoices and payments, so the ledger check stays true."""
    if not user.has_perm("core.add_journalentry"):
        raise PermissionDenied
    s = start()
    if s is None:
        raise ValidationError("Switch the ledger on first (Accounting > Chart of accounts).")
    if day < s:
        raise ValidationError(f"The date cannot be before the ledger start ({s:%b %d, %Y}).")
    memo = (memo or "").strip()
    if not memo:
        raise ValidationError("Say what the entry is for.")
    control = _control_ids()
    if any(ln["account"].pk in control for ln in lines):
        raise ValidationError("Accounts receivable and Accounts payable move only with invoices, bills and payments. Record the change there instead.")
    with transaction.atomic():
        entry = ledger.post(day, lines, memo=memo, source=JournalEntry.Source.MANUAL, user=user)
        _log_entry(user, ChangeLog.Action.CREATED, entry, f"Posted {entry.number}: {memo[:200]}")
    return entry


def reverse_manual(entry, user, reason, day=None):
    """Undo a hand-made entry. Entries made by bills, invoices and payments are undone by voiding the record they came from."""
    if not user.has_perm("core.change_journalentry"):
        raise PermissionDenied
    if entry.source not in (JournalEntry.Source.MANUAL, JournalEntry.Source.OPENING):
        raise ValidationError("This entry came from a bill, invoice or payment. Void that record instead and the ledger follows.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Say why the entry is being reversed.")
    with transaction.atomic():
        when = day or entry.date
        if books.is_locked(when):
            when = timezone.localdate()
        mirror = ledger.reverse(entry, user, date=when, reason=reason)
        _log_entry(user, ChangeLog.Action.CHANGED, entry, f"Reversed by {mirror.number}: {reason[:200]}")
    return mirror
