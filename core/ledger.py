"""
The ledger engine (accounting C1): balanced journal entries, reversals, and the trial balance. Pure rules, no HTML.

* An entry has at least two lines. Each line is a debit or a credit (never both, never zero). Total debits must equal total credits.
* Entries dated in a locked month are refused (core/books.py).
* One record posts once: an entry made from a bill, payment, invoice or credit carries a source key (like "bill:12"), and a second post with the
  same key is refused. Nothing is ever edited or deleted; a mistake is reversed by an entry that swaps every line (reverse()).
* Amounts are whole cents, like everywhere else in Topside.
"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum

from . import books
from .models import Account, JournalEntry, JournalLine


def _line(raw):
    debit, credit = int(raw.get("debit") or 0), int(raw.get("credit") or 0)
    if debit < 0 or credit < 0 or (debit > 0) == (credit > 0):
        raise ValidationError("Each line must be a debit or a credit, with an amount over $0.")
    return {"account": raw["account"], "debit": debit, "credit": credit, "memo": (raw.get("memo") or "")[:300], "job": raw.get("job")}


def post(date, lines, *, memo="", source=JournalEntry.Source.MANUAL, source_key="", user=None, allow_inactive=False):
    """Post one balanced entry. lines: [{"account": Account, "debit": cents | "credit": cents, "memo", "job"}]. Returns the JournalEntry."""
    norm = [_line(x) for x in lines]
    if len(norm) < 2:
        raise ValidationError("An entry needs at least two lines.")
    if not allow_inactive and any(not ln["account"].active for ln in norm):
        raise ValidationError("An entry cannot use an inactive account.")
    debits, credits = sum(ln["debit"] for ln in norm), sum(ln["credit"] for ln in norm)
    if debits != credits:
        raise ValidationError(f"The entry is out of balance: debits ${debits / 100:,.2f}, credits ${credits / 100:,.2f}.")
    books.check_open(date, "This entry")
    with transaction.atomic():
        if source_key and JournalEntry.objects.filter(source_key=source_key).exists():
            raise ValidationError(f"{source_key} has already been posted to the ledger.")
        entry = JournalEntry.objects.create(date=date, memo=(memo or "")[:300], source=source, source_key=source_key, created_by=user)
        JournalLine.objects.bulk_create([JournalLine(entry=entry, account=ln["account"], debit_cents=ln["debit"], credit_cents=ln["credit"], memo=ln["memo"], job=ln["job"]) for ln in norm])
    return entry


def reverse(entry, user, *, date=None, reason=""):
    """Undo an entry by posting its mirror image. An entry can be reversed once; a reversal cannot itself be reversed."""
    if entry.source == JournalEntry.Source.REVERSAL:
        raise ValidationError("A reversal cannot be reversed. Post a new entry instead.")
    if JournalEntry.objects.filter(reversal_of=entry).exists():
        raise ValidationError(f"{entry.number} has already been reversed.")
    when = date or entry.date
    books.check_open(when, "This reversal")
    with transaction.atomic():
        mirror = JournalEntry.objects.create(date=when, memo=(f"Reversal of {entry.number}" + (f": {reason}" if reason else ""))[:300], source=JournalEntry.Source.REVERSAL,
                                             reversal_of=entry, created_by=user)
        JournalLine.objects.bulk_create([JournalLine(entry=mirror, account=ln.account, debit_cents=ln.credit_cents, credit_cents=ln.debit_cents, memo=ln.memo, job=ln.job)
                                         for ln in entry.lines.all()])
    return mirror


def reverse_source(source_key, user, *, date=None, reason=""):
    """Reverse the entry a record made (if it made one that is still standing). Returns the reversal, or None when there is nothing to reverse."""
    entry = JournalEntry.objects.filter(source_key=source_key).first()
    if entry is None or JournalEntry.objects.filter(reversal_of=entry).exists():
        return None
    return reverse(entry, user, date=date, reason=reason)


def trial_balance(as_of=None):
    """Every account with activity: {rows: [{account, debit_cents, credit_cents}], debit_total, credit_total, balanced}. Each row shows the account's net
    in the debit or credit column. Reversed entries net to zero by themselves because the reversal is posted as lines too."""
    lines = JournalLine.objects.all()
    if as_of:
        lines = lines.filter(entry__date__lte=as_of)
    sums = {r["account"]: (r["d"] or 0, r["c"] or 0) for r in lines.values("account").annotate(d=Sum("debit_cents"), c=Sum("credit_cents"))}
    rows = []
    for acct in Account.objects.filter(pk__in=list(sums)).order_by("code", "name"):
        d, c = sums[acct.pk]
        net = d - c
        rows.append({"account": acct, "debit_cents": net if net > 0 else 0, "credit_cents": -net if net < 0 else 0})
    dt, ct = sum(r["debit_cents"] for r in rows), sum(r["credit_cents"] for r in rows)
    return {"rows": rows, "debit_total": dt, "credit_total": ct, "balanced": dt == ct}


def account_balance(account, as_of=None):
    """The account's balance in cents, positive when it sits on its normal side (debit for assets and expenses, credit for the rest)."""
    lines = JournalLine.objects.filter(account=account)
    if as_of:
        lines = lines.filter(entry__date__lte=as_of)
    t = lines.aggregate(d=Sum("debit_cents"), c=Sum("credit_cents"))
    d, c = t["d"] or 0, t["c"] or 0
    return d - c if account.debit_normal else c - d
