"""
Price book from QuickBooks: make price book items from the QuickBooks item list the link has already pulled, so nothing has to be typed or exported.

Pick a QuickBooks item type (for example Non-inventory part, which is what purchase order items usually are) and, if you like, a header the items sit under
(for example P.O. Items). Each matching QuickBooks item becomes a price book item, already matched to its QuickBooks item (so purchase orders can use it straight
away). An item the price book already has by the same name is only matched, never duplicated or changed. Nothing is created until you press the button on the preview,
and what was made can be hidden or deleted again with the Price book clean-up.
No HTML in here, so it can be unit-tested.
"""
import re

from django.db import transaction
from django.db.models import Count, Q

from . import pricebook_cleanup, pricebook_import
from .models import PriceBookItem, QbdRecord

TYPE_LABELS = {"NonInventory": "Non-inventory part", "Inventory": "Inventory part", "Service": "Service", "OtherCharge": "Other charge"}
SHOW = 100


class FromQbError(Exception):
    """Something the office can fix; the message is shown as-is."""


def type_counts():
    """[(type key, label, how many active items QuickBooks has of it)] for the item types a purchase order can use."""
    have = {r["detail"]: r["n"] for r in QbdRecord.objects.filter(kind="item", active=True).values("detail").annotate(n=Count("pk"))}
    return [(key, label, have.get(key, 0)) for key, label in TYPE_LABELS.items()]


def records(item_type, header=""):
    """The active QuickBooks items of this type, optionally only those under a header (any depth; the header item itself is left out)."""
    if item_type not in TYPE_LABELS:
        raise FromQbError("Choose an item type.")
    if not QbdRecord.objects.filter(kind="item").exists():
        raise FromQbError("QuickBooks has not sent its items yet. Use Run the read-only check on the QuickBooks link page first.")
    qs = QbdRecord.objects.filter(kind="item", active=True, detail=item_type)
    h = (header or "").strip()
    if h:
        qs = qs.filter(Q(full_name__istartswith=h.lower() + ":") | Q(parent_name__iexact=h) | Q(parent_name__istartswith=h.lower() + ":"))
    found = list(qs.order_by("full_name"))
    if not found:
        raise FromQbError(f'QuickBooks has no {TYPE_LABELS[item_type].lower()} items{f" under {h!r}" if h else ""}. Check the type and the spelling.')
    return found


def guess_category(rec):
    """shingle, underlayment, flashing... from the words in the item's whole name (its parents included); 'other' when nothing fits."""
    text = " " + re.sub(r"[^a-z0-9]+", " ", (rec.full_name or rec.name).lower()) + " "
    for key, words in pricebook_import.CATEGORY_WORDS.items():
        if key in ("labor", "other"):
            continue
        if any(f" {w} " in text for w in words):
            return key
    return "other"


def _display_names(recs, header):
    """The price book name for each QuickBooks item: its own short name, or (when two would be called the same) its full name without the header."""
    shorts = [(r.name or r.full_name).strip() for r in recs]
    clash = {n.lower() for n in shorts if [s.lower() for s in shorts].count(n.lower()) > 1}
    prefix = (header or "").strip().lower() + ":"
    out = {}
    for r, short in zip(recs, shorts):
        if short.lower() in clash:
            full = r.full_name
            short = full[len(prefix):] if header and full.lower().startswith(prefix) else full
        out[r.pk] = short[:200]
    return out


def make_plan(item_type, header="", rematch=False):
    """-> {rows, new, link, relink, done, skipped}. Each row: {record, name, category, status} where status is new / link (the price book has it, just match it) / done (already matched)
    / relink (the price book item of that name is matched to a different QuickBooks item, and you asked to move it to this one) / skipped (same, and you did not)."""
    recs = records(item_type, header)
    names = _display_names(recs, header)
    existing = {pb.name.strip().lower(): pb for pb in PriceBookItem.objects.all()}
    by_record = {pb.qbd_item_id: pb for pb in PriceBookItem.objects.filter(qbd_item__in=[r.pk for r in recs])}
    rows, counts = [], {"new": 0, "link": 0, "relink": 0, "done": 0, "skipped": 0}
    for r in recs:
        name = names[r.pk]
        if r.pk in by_record:
            status = "done"
        else:
            pb = existing.get(name.lower()) or existing.get((r.full_name or "").strip().lower())
            if pb is None:
                status = "new"
            elif pb.qbd_item_id is None:
                status = "link"
            else:
                status = "relink" if rematch else "skipped"
        counts[status] += 1
        rows.append({"record": r, "name": name, "category": guess_category(r), "status": status})
    return {"rows": rows, **counts, "total": len(rows)}


@transaction.atomic
def apply(user, item_type, header="", rematch=False):
    """Create the new price book items and match the ones that already exist (and, with rematch, move ones matched to a different QuickBooks item). Returns {new, link, relink}."""
    pricebook_cleanup._may(user)
    from django.core.exceptions import PermissionDenied
    if not user.has_perm("core.add_pricebookitem"):
        raise PermissionDenied
    plan = make_plan(item_type, header, rematch)
    made = linked = moved = 0
    existing = {pb.name.strip().lower(): pb for pb in PriceBookItem.objects.all()}
    for row in plan["rows"]:
        r = row["record"]
        if row["status"] == "new":
            PriceBookItem.objects.create(name=row["name"], category=row["category"], qbd_item=r)
            made += 1
        elif row["status"] in ("link", "relink"):
            pb = existing.get(row["name"].lower()) or existing.get((r.full_name or "").strip().lower())
            if pb is not None and (pb.qbd_item_id is None or row["status"] == "relink"):
                pb.qbd_item = r
                pb.save(update_fields=["qbd_item", "updated_at"])
                if row["status"] == "relink":
                    moved += 1
                else:
                    linked += 1
    label = TYPE_LABELS[item_type].lower()
    pricebook_cleanup._log(user, f"Price book filled from QuickBooks ({label}{f', under {header.strip()}' if (header or '').strip() else ''}): {made} added, {linked} matched to existing items, {moved} moved from another QuickBooks item.")
    return {"new": made, "link": linked, "relink": moved}
