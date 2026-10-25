"""
Opening balances (accounting F2): bring the ledger up to where QuickBooks was the day before the ledger starts.

Export the Trial Balance report from QuickBooks Online as of that day (Reports > Trial balance > as of the day before the start > Export to CSV) and
import it here. Every account with a balance gets one line of a single opening entry; accounts are matched by name. The entry must balance, which a
trial balance always does. Income and expense accounts come in too, so this year's profit and loss before the start carries over.
Accounts receivable and payable come in as plain balances: the invoices and bills before the start stay out of the ledger, and as they are paid
the balances run down. The page compares those two balances with what Topside's own records say is open, as a check.
"""
import csv
import re
import io

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Sum

from . import banking, books, ledger, posting
from .models import Account, AccountMap, Bill, ChangeLog, Invoice, JournalEntry

NAME_HEADS = ("account", "account name", "name", "full name")
DEBIT_HEADS = ("debit", "debits")
CREDIT_HEADS = ("credit", "credits")


def _find(header, options):
    for i, h in enumerate(header):
        if h.strip().lower() in options:
            return i
    return None


def parse(text):
    """CSV text -> [{"name", "debit", "credit"}] in cents. Raises ValidationError with a plain message."""
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"), newline="")))
    for n, row in enumerate(rows):
        if _find(row, NAME_HEADS) is not None and _find(row, DEBIT_HEADS) is not None and _find(row, CREDIT_HEADS) is not None:
            head, body = row, rows[n + 1:]
            break
    else:
        raise ValidationError("This does not look like a trial balance. It needs a heading row with the account name, Debit and Credit.")
    ni, di, ci = _find(head, NAME_HEADS), _find(head, DEBIT_HEADS), _find(head, CREDIT_HEADS)
    out = []
    for row in body:
        if len(row) <= max(ni, di, ci) or not row[ni].strip() or row[ni].strip().lower().startswith("total"):
            continue
        try:
            debit, credit = banking.parse_amount(row[di]) or 0, banking.parse_amount(row[ci]) or 0
        except ValueError:
            raise ValidationError(f"The amounts on the {row[ni].strip()} line could not be read.")
        debit, credit = abs(debit), abs(credit)
        if debit or credit:
            out.append({"name": row[ni].strip(), "debit": debit, "credit": credit})
    if not out:
        raise ValidationError("No balances were found under the heading row.")
    return out


def _norm(s):
    return " ".join(s.lower().replace("\u00a0", " ").split())


def _split_number(seg):
    """'1250 Equipment' -> ('1250', 'Equipment'); 'Equipment' -> ('', 'Equipment'). Numbers may carry a dash or dot: '1350.11', '1200-A'."""
    m = re.match(r"^(\d[\w.\-]*)\s+(\S.*)$", seg.strip())
    return (m.group(1), m.group(2).strip()) if m else ("", seg.strip())


class Matcher:
    """Finds the chart account for a name as QuickBooks' trial balance writes it: 'Parent:Child', often with account numbers in front of each part.
    Tries, in order: the exact name; the account number against the chart's numbers; the last part with and without its number; the whole path without numbers."""

    def __init__(self):
        accts = list(Account.objects.all())
        self.by_name, self.by_code = {}, {}
        for a in accts:
            self.by_name.setdefault(_norm(a.name), []).append(a)
            if a.code:
                self.by_code.setdefault(_norm(a.code), []).append(a)
            num, rest = _split_number(a.name)                       # a chart that kept the number in the name: index the pieces too
            if num:
                self.by_code.setdefault(_norm(num), []).append(a)
                self.by_name.setdefault(_norm(rest), []).append(a)

    def _one(self, index, key):
        found = {a.pk: a for a in index.get(_norm(key), [])}
        return next(iter(found.values())) if len(found) == 1 else None

    def find(self, name):
        a = self._one(self.by_name, name)
        if a:
            return a
        parts = [p.strip() for p in name.split(":") if p.strip()]
        if not parts:
            return None
        last = parts[-1]
        num, rest = _split_number(last)
        tries = []
        if num:
            tries.append((self.by_code, num))
        tries += [(self.by_name, last), (self.by_name, rest), (self.by_name, ":".join(_split_number(p)[1] for p in parts)), (self.by_name, ":".join(parts))]
        for index, key in tries:
            a = self._one(index, key)
            if a:
                return a
        return None


def preview(text):
    """{"lines": [{"account", "debit", "credit", "name"}], "unknown": [names], "debit_total", "credit_total", "balanced", "records": [...]}."""
    rows = parse(text)
    m = Matcher()
    lines, unknown = [], []
    for r in rows:
        a = m.find(r["name"])
        if a is None:
            unknown.append(r["name"])
        else:
            lines.append({"account": a, "debit": r["debit"], "credit": r["credit"], "name": r["name"]})
    dt, ct = sum(x["debit"] for x in lines), sum(x["credit"] for x in lines)
    clash = {}
    for x in lines:
        clash.setdefault(x["account"].pk, []).append(x)
    # two trial balance rows landing on one chart account is a wrong match, not something to add up silently
    dupes = [v[0]["account"] for v in clash.values() if len(v) > 1]
    return {"lines": lines, "unknown": unknown, "duplicates": dupes, "debit_total": dt, "credit_total": ct, "balanced": dt == ct and not unknown and not dupes, "records": records_check(lines)}


def records_check(lines):
    """Compare the AR and AP opening balances with what Topside's own records say was open the day before the start. [{label, opening, records, ok}]."""
    s = posting.start()
    out = []
    if s is None:
        return out
    ar, ap = (AccountMap.objects.filter(role=r).first() for r in ("receivable", "payable"))
    from django.utils import timezone
    if ar:
        opening = sum(x["debit"] - x["credit"] for x in lines if x["account"].pk == ar.account_id)
        recs = sum(i.balance_cents for i in Invoice.objects.filter(status=Invoice.Status.SENT).prefetch_related("lines", "payments", "credits")
                   if timezone.localdate(i.sent_at or i.created_at) < s)
        out.append({"label": "Owed by customers (Accounts receivable)", "opening": opening, "records": recs, "ok": opening == recs})
    if ap:
        opening = sum(x["credit"] - x["debit"] for x in lines if x["account"].pk == ap.account_id)
        recs = sum(b.balance_cents for b in Bill.objects.filter(status=Bill.Status.OPEN, bill_date__lt=s).prefetch_related("lines", "payments"))
        out.append({"label": "Owed to suppliers and subs (Accounts payable)", "opening": opening, "records": recs, "ok": opening == recs})
    return out


def standing():
    """Opening entries that have not been reversed."""
    return [e for e in JournalEntry.objects.filter(source=JournalEntry.Source.OPENING, reversal_of__isnull=True) if not JournalEntry.objects.filter(reversal_of=e).exists()]


def post(user, day, text):
    """Post the opening entry. Owner only. One at a time: reverse the standing one (Journal entries) before posting a corrected file."""
    if not user.has_perm("core.delete_account"):
        raise PermissionDenied
    s = posting.start()
    if s is None:
        raise ValidationError("Switch the ledger on first (Accounting > Chart of accounts).")
    if day >= s:
        raise ValidationError(f"Opening balances are as of the day before the ledger starts, so the date must be before {s:%b %d, %Y}.")
    if standing():
        raise ValidationError("Opening balances are already posted. Reverse that entry first if you need to replace it.")
    p = preview(text)
    if p["unknown"]:
        raise ValidationError("These accounts are not in your chart of accounts yet: " + ", ".join(p["unknown"][:8]) + ("..." if len(p["unknown"]) > 8 else "") + ". Import the account list again, then retry.")
    if p["duplicates"]:
        raise ValidationError("Two rows in the file matched the same account: " + ", ".join(str(a) for a in p["duplicates"][:5]) + ". Check the names in your chart of accounts.")
    if p["debit_total"] != p["credit_total"]:
        raise ValidationError(f"The balances do not balance: debits ${p['debit_total'] / 100:,.2f}, credits ${p['credit_total'] / 100:,.2f}.")
    lines = [{"account": x["account"], "debit": x["debit"], "credit": x["credit"], "memo": "Opening balance"} for x in p["lines"]]
    with transaction.atomic():
        n = JournalEntry.objects.filter(source=JournalEntry.Source.OPENING).count()
        entry = ledger.post(day, lines, memo=f"Opening balances as of {day:%b %d, %Y}", source=JournalEntry.Source.OPENING, source_key=f"opening:{n + 1}", user=user, allow_inactive=True)
        ChangeLog.objects.create(user=user, who=(user.get_full_name() or user.get_username())[:150], action=ChangeLog.Action.CREATED, model="journalentry", label="Opening balances",
                                 object_id=entry.pk, object_repr=f"{entry.number} opening balances"[:200], changes=[{"field": "Note", "old": "", "new": f"Posted {len(lines)} opening balances as of {day.isoformat()}."}])
    return entry
