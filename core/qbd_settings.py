"""
QuickBooks Desktop: which of QuickBooks' own items and accounts Topside uses when it starts sending invoices and payments (r291).

Nothing here sends anything. It only records the choices, picked from the lists QuickBooks has already sent (core/qbd.py), so that later steps can refer to the exact
QuickBooks record (its ListID) and never to a name that might be misspelled.
"""
import re

from django.core.exceptions import PermissionDenied, ValidationError

from . import qbd
from .models import QbdRecord

ITEM_TYPES = ("Service", "NonInventory", "OtherCharge", "Inventory")
TYPE_LABELS = {"NonInventory": "Non-inventory part", "Inventory": "Inventory part", "Service": "Service", "OtherCharge": "Other charge"}


def type_label(detail):
    """A QuickBooks item type in words (Non-inventory part, Inventory part ...). A type not listed is spaced out: InventoryAssembly -> Inventory assembly."""
    if not detail:
        return ""
    return TYPE_LABELS.get(detail) or re.sub(r"(?<!^)(?=[A-Z])", " ", detail).capitalize()

# field on QbdLink -> (what it is, what it is for, record kind, allowed QuickBooks types, words that suggest it)
FIELDS = [
    ("invoice_item", "Item on invoice lines", "The QuickBooks item every invoice line uses (invoices carry no sales tax).", "item", ITEM_TYPES, ("services", "roofing", "labor")),
    ("po_item", "Item for typed-in purchase order lines", "Only for a purchase order line that is typed in by hand instead of picked from the price book. Leave blank to hold such orders back until the line is added to the price book.", "item", ITEM_TYPES, ("other material", "materials", "supplies")),
    ("po_sub_item", "Item for subcontractor labor on purchase orders", "The QuickBooks item subcontractor purchase orders use (a service or other charge item for labor). Leave blank until subcontractor purchase orders are sent.", "item", ITEM_TYPES, ("subcontract", "labor", "installation")),
    ("deposit_item", "Item on deposit invoices", "Only if deposits use a different item. Leave blank to use the invoice item.", "item", ITEM_TYPES, ("deposit",)),
    ("ar_account", "Accounts receivable", "Where unpaid invoices sit.", "account", ("AccountsReceivable",), ("accounts receivable",)),
    ("undeposited_account", "Undeposited funds", "Where a customer payment lands before it is deposited at the bank.", "account", ("OtherCurrentAsset", "Bank"), ("undeposited",)),
    ("fee_account", "Stripe fees", "The expense account Stripe's processing fees are charged to.", "account", ("Expense", "OtherExpense", "CostOfGoodsSold"), ("stripe", "merchant", "processing", "fee")),
    ("bank_account", "Bank for Stripe payouts", "The bank account Stripe's payouts are deposited into.", "account", ("Bank",), ("checking", "operating", "bank")),
]
FIELD_NAMES = [f[0] for f in FIELDS]


def choices(kind, types):
    return list(QbdRecord.objects.filter(kind=kind, active=True, detail__in=types).order_by("full_name"))


def options():
    """-> [{field, label, help, choices:[records], suggested: record or None}] for the settings page."""
    lk = qbd.link()
    out = []
    for field, label, help_, kind, types, words in FIELDS:
        recs = choices(kind, types)
        current = getattr(lk, field)
        suggested = None
        if current is None:
            for w in words:
                suggested = next((r for r in recs if w in r.full_name.lower()), None)
                if suggested:
                    break
        out.append({"field": field, "label": label, "help": help_, "choices": recs, "current": current, "suggested": suggested})
    return out


def save(user, posted):
    """posted: {field: record pk or ''}. Only owners; each pick must be one of the allowed records of that kind. Returns the number of changes."""
    if not user.has_perm("core.change_qbdlink"):
        raise PermissionDenied
    lk = qbd.link()
    changes = []
    for field, label, _h, kind, types, _w in FIELDS:
        raw = (posted.get(field) or "").strip()
        if not raw:
            rec = None
        else:
            rec = QbdRecord.objects.filter(pk=int(raw) if raw.isdigit() else 0, kind=kind, active=True, detail__in=types).first()
            if rec is None:
                raise ValidationError(f"That is not one of QuickBooks' choices for \"{label}\".")
        if (getattr(lk, field + "_id") or None) != (rec.pk if rec else None):
            setattr(lk, field, rec)
            changes.append(f"{label}: {rec.full_name if rec else 'none'}")
    if "job_label" in posted:                                          # the word a job with no name of its own is called when matching it to QuickBooks
        label = " ".join((posted.get("job_label") or "").split())[:60] or "Roofing"
        if label != lk.job_label:
            lk.job_label = label
            changes.append(f"Job name in QuickBooks: {label}")
    if changes:
        lk.save()
        qbd._log(user, "QuickBooks settings changed. " + "; ".join(changes))
    return len(changes)


def missing():
    """Labels of the required choices that are not set yet (the deposit item is optional)."""
    lk = qbd.link()
    return [label for field, label, *_ in FIELDS if field not in ("deposit_item", "po_item", "po_sub_item") and getattr(lk, field) is None]
