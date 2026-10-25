"""
Bank and card statements (accounting D1, D2): import, find the payment each line belongs to, or enter it. Pure rules, no HTML; screens are core/bank_views.py.

* Import: a CSV from the bank. Columns are found by their headings (Date, Description, and either Amount or Debit/Credit columns; Balance is optional).
  Importing the same or an overlapping file again adds only the rows not already here.
* Each line's amount is in the account's own sign: into a bank account is +, a card purchase is -.
* A line ends up in one of four states: matched to a customer payment or bill payment already recorded, entered (a ledger entry made from it: a fee, an
  expense with no bill, a deposit that is not a customer payment), paired as a transfer between two of our accounts, or ignored.
* Matching a bill payment or customer payment on the CARD account moves the money in the ledger from the main bank account to the card account
  (a reclass entry), because bills and payments are posted to the main bank account first. Unmatching takes that back.
* Entering, pairing and reclassing post ledger entries (core/ledger.py), so they need the ledger on and a date in an open month. Lines locked into a
  finished reconciliation cannot be changed.
"""
import csv
import hashlib
import io
import re
from collections import Counter
from datetime import date, datetime, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from . import books, ledger, posting
from .models import (Account, AccountMap, BankAccount, BankImport, BankTransaction, BillPayment, ChangeLog, JournalEntry, Payment)

DATE_HEADS = ("date", "posted date", "posting date", "transaction date", "trans date", "post date", "posted")
DESC_HEADS = ("description", "memo", "payee", "details", "name", "transaction description", "original description")
AMOUNT_HEADS = ("amount", "transaction amount")
DEBIT_HEADS = ("debit", "debits", "withdrawal", "withdrawals", "money out", "payments")
CREDIT_HEADS = ("credit", "credits", "deposit", "deposits", "money in")
BALANCE_HEADS = ("balance", "running balance", "ledger balance")
DATE_FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%m-%d-%Y", "%b %d, %Y", "%d-%b-%Y", "%Y/%m/%d")
MATCH_WINDOW_DAYS = 7
MAX_FILE = 5 * 1024 * 1024


def _who(user):
    return (user.get_full_name() or user.get_username())[:150]


def _need(user, perm):
    if not user.has_perm(perm):
        raise PermissionDenied


def _log(user, action, label, obj, text, model="banktransaction"):
    ChangeLog.objects.create(user=user, who=_who(user), action=action, model=model, label=label, object_id=obj.pk, object_repr=str(obj)[:200],
                             changes=[{"field": "Note", "old": "", "new": text}])


# ---- reading the file -------------------------------------------------------------------------------------------
def _find(header, options):
    for i, h in enumerate(header):
        if h.strip().lower() in options:
            return i
    return None


def parse_date(text):
    t = (text or "").strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    raise ValueError(t)


def parse_amount(text):
    """'1,234.56' -> 123456 ; '(12.00)' and '-12.00' -> -1200 ; '' -> None."""
    t = (text or "").strip().replace("$", "").replace(",", "").replace(" ", "")
    if not t:
        return None
    neg = t.startswith("(") and t.endswith(")") or t.startswith("-") or t.endswith("-")
    t = t.strip("()-")
    if t.upper().endswith(("CR", "DR")):
        neg = neg or t.upper().endswith("DR")
        t = t[:-2]
    from decimal import Decimal, InvalidOperation
    try:
        cents = int((Decimal(t) * 100).quantize(Decimal(1)))
    except InvalidOperation:
        raise ValueError(text)
    return -cents if neg else cents


def parse(text, bank_account):
    """CSV text -> [{"date", "description", "amount", "balance"}] in the account's sign. Raises ValidationError with a plain message."""
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"), newline="")))
    for n, row in enumerate(rows):
        di = _find(row, DATE_HEADS)
        has_amt = _find(row, AMOUNT_HEADS) is not None or (_find(row, DEBIT_HEADS) is not None or _find(row, CREDIT_HEADS) is not None)
        if di is not None and has_amt:
            head, body = row, rows[n + 1:]
            break
    else:
        raise ValidationError("This does not look like a bank statement file. It needs a heading row with Date and Amount (or Debit and Credit).")
    di, ci = _find(head, DATE_HEADS), _find(head, DESC_HEADS)
    ai, dbi, cri, bi = _find(head, AMOUNT_HEADS), _find(head, DEBIT_HEADS), _find(head, CREDIT_HEADS), _find(head, BALANCE_HEADS)
    out, bad = [], 0
    for row in body:
        if not any(c.strip() for c in row) or len(row) <= di or not row[di].strip():
            continue
        try:
            when = parse_date(row[di])
            if ai is not None and len(row) > ai and row[ai].strip():
                amt = parse_amount(row[ai])
                if bank_account.kind == BankAccount.Kind.CARD and bank_account.charges_positive:
                    amt = -amt
            else:
                debit = parse_amount(row[dbi]) if dbi is not None and len(row) > dbi else None
                credit = parse_amount(row[cri]) if cri is not None and len(row) > cri else None
                if debit is None and credit is None:
                    continue
                amt = abs(credit or 0) - abs(debit or 0)
            bal = parse_amount(row[bi]) if bi is not None and len(row) > bi else None
        except ValueError:
            bad += 1
            continue
        if amt == 0:
            continue
        out.append({"date": when, "description": re.sub(r"\s+", " ", row[ci].strip())[:300] if ci is not None and len(row) > ci else "", "amount": amt, "balance": bal})
    if bad and not out:
        raise ValidationError("None of the rows could be read. Check the date and amount columns.")
    if not out:
        raise ValidationError("No transactions were found under the heading row.")
    return out


def _base(bank_account, row):
    key = f"{row['date'].isoformat()}|{row['amount']}|{row['description'].lower()}"
    return hashlib.sha1(key.encode()).hexdigest()[:40]


def import_file(user, bank_account, text, filename=""):
    """Add the new rows of a statement file. Returns the BankImport."""
    _need(user, "core.add_banktransaction")
    if not bank_account.active:
        raise ValidationError("This account is switched off.")
    rows = parse(text, bank_account)
    with transaction.atomic():
        existing = Counter(BankTransaction.objects.filter(bank_account=bank_account).values_list("fingerprint", flat=True).iterator())
        have = Counter()
        for fp, n in existing.items():
            have[fp.split("#")[0]] += 1
        seen, added, skipped = Counter(), 0, 0
        imp = BankImport.objects.create(bank_account=bank_account, filename=filename[:200], imported_by=user, rows_in_file=len(rows))
        for r in rows:                                          # identical rows (two $5 coffees) are told apart by how many came before in the file
            b = _base(bank_account, r)
            k = seen[b]
            seen[b] += 1
            if k < have[b]:
                skipped += 1
                continue
            BankTransaction.objects.create(bank_account=bank_account, imported=imp, date=r["date"], description=r["description"], amount_cents=r["amount"],
                                           balance_cents=r["balance"], fingerprint=f"{b}#{k}")
            added += 1
        imp.rows_added, imp.rows_skipped = added, skipped
        imp.save(update_fields=["rows_added", "rows_skipped", "updated_at"])
        _log(user, ChangeLog.Action.CREATED, "Statement import", imp, f"Imported {filename or 'a file'} into {bank_account}: {added} new, {skipped} already here.", model="bankimport")
    return imp


# ---- finding what a line belongs to -----------------------------------------------------------------------------
def _words(text):
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2}


def suggestions(txn, limit=5):
    """Payments already recorded that could be this line: same amount, within a week. [{"kind", "id", "label", "date", "days"}] best first."""
    if txn.status != BankTransaction.Status.NEW:
        return []
    lo, hi = txn.date - timedelta(days=MATCH_WINDOW_DAYS), txn.date + timedelta(days=MATCH_WINDOW_DAYS)
    desc = _words(txn.description)
    out = []
    pays = Payment.objects.filter(amount_cents=txn.amount_cents, received_at__range=(lo, hi), bank_transactions__isnull=True).select_related("invoice__job__primary_contact")
    for p in pays:
        who = p.invoice.job.primary_contact.name
        out.append({"kind": "payment", "id": p.pk, "date": p.received_at, "days": abs((p.received_at - txn.date).days),
                    "label": f"{'Refund to' if p.amount_cents < 0 else 'Payment from'} {who} ({p.get_method_display()})", "hit": bool(desc & _words(who))})
    if txn.amount_cents < 0:
        bps = BillPayment.objects.filter(amount_cents=-txn.amount_cents, status=BillPayment.Status.OK, paid_on__range=(lo, hi), bank_transactions__isnull=True).select_related("bill__supplier", "bill__subcontractor")
        for p in bps:
            out.append({"kind": "bill_payment", "id": p.pk, "date": p.paid_on, "days": abs((p.paid_on - txn.date).days),
                        "label": f"Payment to {p.bill.vendor_name} ({p.get_method_display()})", "hit": bool(desc & _words(p.bill.vendor_name))})
    out.sort(key=lambda c: (not c["hit"], c["days"]))
    return out[:limit]


def transfer_candidates(txn, limit=3):
    """The other side of a transfer between our own accounts: same amount, opposite sign, other account, within a week, not yet handled."""
    if txn.status != BankTransaction.Status.NEW:
        return []
    return list(BankTransaction.objects.filter(status=BankTransaction.Status.NEW, amount_cents=-txn.amount_cents, date__range=(txn.date - timedelta(days=MATCH_WINDOW_DAYS), txn.date + timedelta(days=MATCH_WINDOW_DAYS)))
                .exclude(bank_account=txn.bank_account).exclude(pk=txn.pk).select_related("bank_account")[:limit])


def _editable(txn):
    if txn.reconciliation_id:
        raise ValidationError("This line is part of a finished reconciliation, so it is locked. Reopen that reconciliation first.")


def _entry_key(prefix, txn):
    return f"{prefix}:{txn.pk}"


def _post(txn, lines, memo, key, user):
    return ledger.post(txn.date, lines, memo=memo[:300], source=JournalEntry.Source.BANK, source_key=key, user=user)


def _record_date(kind, rec):
    return rec.received_at if kind == "payment" else rec.paid_on


def match(user, txn, kind, record_id):
    """Match a line to a payment already recorded. Moves the money in the ledger to this account when it is not the main bank account."""
    _need(user, "core.change_banktransaction")
    _editable(txn)
    if txn.status != BankTransaction.Status.NEW:
        raise ValidationError("This line has already been handled.")
    if kind == "payment":
        rec = Payment.objects.filter(pk=record_id, bank_transactions__isnull=True).first()
        amount = rec.amount_cents if rec else None
    elif kind == "bill_payment":
        rec = BillPayment.objects.filter(pk=record_id, status=BillPayment.Status.OK, bank_transactions__isnull=True).first()
        amount = -rec.amount_cents if rec else None
    else:
        raise ValidationError("Unknown kind of match.")
    if rec is None:
        raise ValidationError("That payment is already matched to another line, or no longer exists.")
    if amount != txn.amount_cents:
        raise ValidationError("The amounts do not agree, so these cannot be the same payment.")
    with transaction.atomic():
        entry = None
        if posting.is_on() and posting.active_for(_record_date(kind, rec)):
            main = posting._role("bank")
            if txn.bank_account.account_id != main.pk:
                move = abs(txn.amount_cents)
                debit_acct, credit_acct = (txn.bank_account.account, main) if txn.amount_cents > 0 else (main, txn.bank_account.account)
                entry = _post(txn, [{"account": debit_acct, "debit": move}, {"account": credit_acct, "credit": move}],
                              f"Moved to {txn.bank_account}: {txn.description}", _entry_key("bankmatch", txn), user)
        if kind == "payment":
            txn.customer_payment = rec
        else:
            txn.bill_payment = rec
        txn.entry, txn.status = entry, BankTransaction.Status.MATCHED
        txn.save(update_fields=["customer_payment", "bill_payment", "entry", "status", "updated_at"])
        _log(user, ChangeLog.Action.CHANGED, "Bank line", txn, f"Matched to {kind.replace('_', ' ')} #{rec.pk}.")
    return txn


def auto_match(user, bank_account=None):
    """Match every new line that has exactly one candidate on the same day or the days around it, where nothing else competes for that payment.
    Returns how many were matched."""
    qs = BankTransaction.objects.filter(status=BankTransaction.Status.NEW, reconciliation__isnull=True)
    if bank_account is not None:
        qs = qs.filter(bank_account=bank_account)
    cands = {}
    for t in qs.order_by("date", "id"):
        c = [x for x in suggestions(t) if x["days"] <= 3]
        if len(c) == 1:
            cands[t.pk] = (t, c[0])
    taken = Counter((c["kind"], c["id"]) for _, c in cands.values())
    n = 0
    for t, c in cands.values():
        if taken[(c["kind"], c["id"])] != 1:
            continue                                            # two lines want the same payment: leave both for a person
        try:
            match(user, t, c["kind"], c["id"])
            n += 1
        except ValidationError:
            continue
    return n


def categorize(user, txn, account, memo=""):
    """Enter a line that has no recorded payment as a ledger entry against another account (a fee, an expense, an owner draw...)."""
    _need(user, "core.change_banktransaction")
    _editable(txn)
    if txn.status != BankTransaction.Status.NEW:
        raise ValidationError("This line has already been handled.")
    s = posting.start()
    if s is None:
        raise ValidationError("Switch the ledger on first (Accounting > Chart of accounts).")
    if txn.date < s:
        raise ValidationError(f"This line is dated before the ledger starts ({s:%b %d, %Y}). Ignore it, or reconcile with it as is.")
    if not account.active or account.pk == txn.bank_account.account_id:
        raise ValidationError("Choose another, active account.")
    if account.pk in posting._control_ids():
        raise ValidationError("Accounts receivable and payable move only with invoices, bills and payments. Match the line to the payment instead.")
    move = abs(txn.amount_cents)
    mine = txn.bank_account.account
    lines = ([{"account": mine, "debit": move, "memo": txn.description}, {"account": account, "credit": move, "memo": txn.description}] if txn.amount_cents > 0 else
             [{"account": account, "debit": move, "memo": txn.description}, {"account": mine, "credit": move, "memo": txn.description}])
    with transaction.atomic():
        entry = _post(txn, lines, (memo or txn.description or "Bank line"), _entry_key("bankcat", txn), user)
        txn.entry, txn.status, txn.note = entry, BankTransaction.Status.POSTED, (memo or "")[:200]
        txn.save(update_fields=["entry", "status", "note", "updated_at"])
        _log(user, ChangeLog.Action.CHANGED, "Bank line", txn, f"Entered as {entry.number} against {account}.")
    return txn


def pair_transfer(user, txn, other):
    """Two lines that are the same money moving between our own accounts (paying the card from checking). Posts one entry and settles both."""
    _need(user, "core.change_banktransaction")
    for t in (txn, other):
        _editable(t)
        if t.status != BankTransaction.Status.NEW:
            raise ValidationError("One of these lines has already been handled.")
    if txn.amount_cents != -other.amount_cents or txn.bank_account_id == other.bank_account_id:
        raise ValidationError("A transfer needs one line going out of one account and the same amount coming into another.")
    s = posting.start()
    if s is None:
        raise ValidationError("Switch the ledger on first (Accounting > Chart of accounts).")
    day = max(txn.date, other.date)
    if min(txn.date, other.date) < s:
        raise ValidationError(f"These lines are dated before the ledger starts ({s:%b %d, %Y}). Ignore them instead.")
    into, out = (txn, other) if txn.amount_cents > 0 else (other, txn)
    move = into.amount_cents
    with transaction.atomic():
        key = _entry_key("banktransfer", min(txn, other, key=lambda t: t.pk))
        entry = ledger.post(day, [{"account": into.bank_account.account, "debit": move}, {"account": out.bank_account.account, "credit": move}],
                            memo=f"Transfer {out.bank_account} to {into.bank_account}", source=JournalEntry.Source.BANK, source_key=key, user=user)
        for t in (txn, other):
            t.entry, t.status = entry, BankTransaction.Status.POSTED
            t.save(update_fields=["entry", "status", "updated_at"])
        _log(user, ChangeLog.Action.CHANGED, "Bank line", txn, f"Paired as a transfer with {other.bank_account} ({entry.number}).")
    return entry


def ignore(user, txn, note=""):
    _need(user, "core.change_banktransaction")
    _editable(txn)
    if txn.status != BankTransaction.Status.NEW:
        raise ValidationError("This line has already been handled.")
    txn.status, txn.note = BankTransaction.Status.IGNORED, (note or "")[:200]
    txn.save(update_fields=["status", "note", "updated_at"])
    _log(user, ChangeLog.Action.CHANGED, "Bank line", txn, f"Ignored{': ' + note[:100] if note else ''}.")
    return txn


def undo(user, txn, reason=""):
    """Put a handled line back to 'needs review'. Takes back the ledger entry it made (and its transfer partner, if paired)."""
    _need(user, "core.change_banktransaction")
    _editable(txn)
    if txn.status == BankTransaction.Status.NEW:
        raise ValidationError("This line is already waiting for review.")
    group = [txn]
    if txn.entry_id and txn.entry.source_key.startswith("banktransfer:"):
        group = list(BankTransaction.objects.filter(entry=txn.entry))
        for t in group:
            _editable(t)
    with transaction.atomic():
        if txn.entry_id:
            ledger.reverse(txn.entry, user, date=txn.entry.date, reason=reason or "Bank line undone")
        for t in group:
            t.customer_payment = t.bill_payment = t.entry = None
            t.status, t.note = BankTransaction.Status.NEW, ""
            t.save(update_fields=["customer_payment", "bill_payment", "entry", "status", "note", "updated_at"])
        _log(user, ChangeLog.Action.CHANGED, "Bank line", txn, f"Put back to review{': ' + reason[:100] if reason else ''}.")
    return txn


# ---- accounts ---------------------------------------------------------------------------------------------------
def add_account(user, name, ledger_account, kind, charges_positive=False):
    _need(user, "core.add_bankaccount")
    name = (name or "").strip()
    if not name:
        raise ValidationError("Give the account a name.")
    if kind not in BankAccount.Kind.values:
        raise ValidationError("Choose checking or credit card.")
    want = Account.Kind.ASSET if kind == BankAccount.Kind.CHECKING else Account.Kind.LIABILITY
    if ledger_account.kind != want:
        raise ValidationError(f"A {'bank account' if want == 'asset' else 'credit card'} must use a ledger {want} account.")
    if BankAccount.objects.filter(account=ledger_account).exists():
        raise ValidationError(f"{ledger_account} already belongs to another bank account.")
    if BankAccount.objects.filter(name__iexact=name).exists():
        raise ValidationError(f"There is already an account called {name}.")
    ba = BankAccount.objects.create(name=name[:100], account=ledger_account, kind=kind, charges_positive=bool(charges_positive) and kind == BankAccount.Kind.CARD)
    _log(user, ChangeLog.Action.CREATED, "Bank account", ba, f"Added {ba} ({ledger_account}).", model="bankaccount")
    return ba
