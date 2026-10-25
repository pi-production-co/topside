"""
Chart of accounts import (accounting C1): read QuickBooks' account list (a CSV export) into ledger accounts.

In QuickBooks Online: Settings (gear) > Chart of accounts > the export button above the list (or Reports > Account List > Export). Open it in Excel and
save as CSV. Columns are found by their headings, so extra or reordered columns do not matter. Needed: the account's name and its Type.
Running it again updates existing accounts (matched by name) and adds new ones. Nothing is ever deleted.
"""
import csv
import io

from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Account

KIND_OF_TYPE = {
    "bank": "asset", "accounts receivable": "asset", "accounts receivable (a/r)": "asset", "other current assets": "asset", "other current asset": "asset",
    "fixed assets": "asset", "fixed asset": "asset", "other assets": "asset", "other asset": "asset",
    "accounts payable": "liability", "accounts payable (a/p)": "liability", "credit card": "liability", "other current liabilities": "liability",
    "other current liability": "liability", "long term liabilities": "liability", "long term liability": "liability",
    "equity": "equity",
    "income": "income", "other income": "income",
    "cost of goods sold": "expense", "expenses": "expense", "expense": "expense", "other expense": "expense", "other expenses": "expense",
}
NAME_HEADS = ("account", "account name", "name", "full name", "account full name")
CODE_HEADS = ("account #", "account number", "number", "acct #", "code", "no.")
TYPE_HEADS = ("type", "account type")
DETAIL_HEADS = ("detail type", "detail")


def _find(header, options):
    for i, h in enumerate(header):
        if h.strip().lower() in options:
            return i
    return None


def parse(text):
    """CSV text -> [{"name", "code", "type", "detail"}]. Raises ValidationError with a plain message when the file is not an account list."""
    text = text.lstrip("﻿")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    for n, row in enumerate(rows):                                           # exports often start with a title or blank lines before the headings
        if _find(row, NAME_HEADS) is not None and _find(row, TYPE_HEADS) is not None:
            head, body = row, rows[n + 1:]
            break
    else:
        raise ValidationError("This does not look like an account list. It needs a heading row with the account name and its Type.")
    ni, ti = _find(head, NAME_HEADS), _find(head, TYPE_HEADS)
    ci, di = _find(head, CODE_HEADS), _find(head, DETAIL_HEADS)
    out = []
    for row in body:
        if len(row) <= max(ni, ti) or not row[ni].strip() or not row[ti].strip():
            continue                                                         # blank lines, totals and notes at the bottom
        out.append({"name": row[ni].strip(), "type": row[ti].strip(), "code": row[ci].strip() if ci is not None and ci < len(row) else "",
                    "detail": row[di].strip() if di is not None and di < len(row) else ""})
    if not out:
        raise ValidationError("No accounts were found under the heading row.")
    return out


def import_accounts(text):
    """Create or update accounts from an export. Returns {"added", "updated", "unchanged"}. All or nothing: an unknown type stops the whole import."""
    rows = parse(text)
    unknown = sorted({r["type"] for r in rows if r["type"].lower() not in KIND_OF_TYPE})
    if unknown:
        raise ValidationError("These account types are not recognised: " + ", ".join(unknown) + ". Nothing was imported.")
    counts = {"added": 0, "updated": 0, "unchanged": 0}
    with transaction.atomic():
        for r in rows:
            kind = KIND_OF_TYPE[r["type"].lower()]
            acct = Account.objects.filter(name=r["name"][:150]).first()
            if acct is None:
                Account.objects.create(name=r["name"][:150], code=r["code"][:20], kind=kind, detail=r["detail"][:80] or r["type"][:80], qbo_type=r["type"][:40])
                counts["added"] += 1
            elif (acct.kind, acct.code or "", acct.detail, acct.qbo_type) != (kind, r["code"][:20] or acct.code or "", r["detail"][:80] or r["type"][:80], r["type"][:40]):
                if acct.lines.exists() and acct.kind != kind:
                    raise ValidationError(f"{acct.name} already has ledger entries, so its type cannot change from {acct.get_kind_display()} to {kind}. Nothing was imported.")
                acct.kind, acct.code, acct.detail, acct.qbo_type = kind, r["code"][:20] or acct.code, r["detail"][:80] or r["type"][:80], r["type"][:40]
                acct.save()
                counts["updated"] += 1
            else:
                counts["unchanged"] += 1
    return counts


def match_expense_accounts():
    """Point each unmapped expense account (the Phase A list) at the ledger expense account with the same name. Returns how many were matched."""
    from .models import ExpenseAccount
    by_name = {a.name.lower(): a for a in Account.objects.filter(kind=Account.Kind.EXPENSE, active=True)}
    n = 0
    for ea in ExpenseAccount.objects.filter(ledger_account__isnull=True):
        hit = by_name.get(ea.name.lower())
        if hit:
            ea.ledger_account = hit
            ea.save(update_fields=["ledger_account", "updated_at"])
            n += 1
    return n


# What each starting expense account usually is called in a QuickBooks chart like P.I.'s. Only offered as a suggestion; the person confirms it.
HINTS = {
    "materials": ["COC - Materials"], "subcontractor labor": ["COC - Subcontractors"], "equipment and dumpster rental": ["COC - Equipment Rental"],
    "permits and fees": ["COC - Permits/Licenses/Bonds"], "disposal": ["COC - Waste Removal"], "fuel": ["Auto & Truck", "COC - Auto & Truck"],
    "vehicle repairs": ["Auto & Truck"], "insurance": ["Insurance Expense"], "tools and shop supplies": ["Hand Tools & Equipment"],
    "office supplies": ["Office Expenses"], "software and subscriptions": ["Dues & Subscriptions"], "advertising": ["Advertising"],
    "professional fees": ["Professional Fees"], "uniforms and safety gear": ["Uniforms & Protective"], "utilities and phone": ["Utilities"],
    "rent": ["Rent"], "miscellaneous": ["Uncategorized Expense"],
}


def suggest(expense_account, accounts):
    """The ledger expense account most likely meant for this expense account: its saved link, else a known hint, else the closest name. accounts: active expense Accounts."""
    import difflib
    if expense_account.ledger_account_id:
        return expense_account.ledger_account
    by_name = {a.name.lower(): a for a in accounts}
    for hint in HINTS.get(expense_account.name.lower(), []):
        if hint.lower() in by_name:
            return by_name[hint.lower()]
    close = difflib.get_close_matches(expense_account.name.lower(), list(by_name), n=1, cutoff=0.75)
    return by_name[close[0]] if close else None
