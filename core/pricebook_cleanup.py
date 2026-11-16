"""
Price book clean-up: undo an import, or keep only the materials you actually order.

The spreadsheet import (core/pricebook_import.py) does not remember which items it added, so this finds them again two ways:
  * "Not under a QuickBooks header": a price book item with no same-named or similar-named QuickBooks item under a header you name (for example "P.O. Items"),
    using the item list the QuickBooks link has pulled. Items already matched to a QuickBooks item under that header are always kept.
  * "An import batch": items created within a few minutes of each other, which is what one import looks like.
  * "Hidden items": to bring back, or finally delete.
Two actions, and the gentle one is the usual choice:
  * HIDE: the item is switched off (Active unticked). It disappears from pickers, but stays on every list, order and estimate that already uses it, and can be shown again.
  * DELETE: permanent, and only for items not used on any material list, order, estimate or template. Items that are used are skipped (hide them instead).
Every action is written to the change history (Setup > Activity). No HTML in here, so it can be unit-tested.
"""
import difflib
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from . import qbd, qbd_match, qbd_orders
from .models import ChangeLog, EstimateLine, MaterialListItem, MaterialOrderLine, MaterialTemplateItem, PriceBookItem, QbdRecord

BATCH_GAP = timedelta(minutes=10)           # items created less than this apart belong to the same import
MIN_BATCH = 5                               # fewer than this is someone adding items by hand, not an import
SIMILAR = 0.72                              # how alike two names must be to count as "probably the same item"
SAMPLE = 40
USERS_OF_ITEMS = (EstimateLine, MaterialOrderLine, MaterialTemplateItem, MaterialListItem)


class CleanupError(Exception):
    """Something the office can fix; the message is shown as-is."""


def use_counts():
    """{price book item id: how many list lines, order lines, estimate lines and template lines use it}"""
    out = {}
    for model in USERS_OF_ITEMS:
        for row in model.objects.filter(price_book_item__isnull=False).values("price_book_item").annotate(n=Count("pk")):
            out[row["price_book_item"]] = out.get(row["price_book_item"], 0) + row["n"]
    return out


# --- scopes: which items are we talking about -----------------------------------------------------------------------------------------------------
def header_records(header, item_type=""):
    """The active QuickBooks items to keep: those under a header (any depth; the header item itself is not one of them), those of one item type
    (such as NonInventory), or both together. At least one of the two must be given."""
    h = (header or "").strip()
    if not h and not item_type:
        raise CleanupError("Type the QuickBooks header whose items you want to keep (for example P.O. Items), or choose an item type.")
    qs = QbdRecord.objects.filter(kind="item", active=True)
    if item_type:
        qs = qs.filter(detail=item_type)
    if h:
        prefix = h.lower() + ":"
        qs = qs.filter(Q(full_name__istartswith=prefix) | Q(parent_name__iexact=h) | Q(parent_name__istartswith=prefix))
    records = list(qs)
    if not records:
        if not QbdRecord.objects.filter(kind="item").exists():
            raise CleanupError("QuickBooks has not sent its items yet. Use Run the read-only check on the QuickBooks link page first.")
        what = " and ".join(x for x in ((f"of type {item_type}" if item_type else ""), (f'under "{h}"' if h else "")) if x)
        raise CleanupError(f"QuickBooks has no items {what}. Check the spelling and the type.")
    return records


def _similar(name, records):
    """Is any of these QuickBooks items probably the same material under a slightly different name?"""
    want = qbd_match.norm(name)
    tokens = set(qbd_match._tokens(name))
    if not want:
        return False
    for rec in records:
        got = qbd_match.norm(rec.name or rec.full_name)
        if tokens & set(qbd_match._tokens(rec.name or rec.full_name)) and difflib.SequenceMatcher(None, want, got).ratio() >= SIMILAR:
            return True
    return False


def not_under_header(header, item_type=""):
    """-> (items with no match under the header, how many were kept because they match or look like a match). Nothing is ever dropped on a guess:
    a similar name counts as a match."""
    records = header_records(header, item_type)
    finder = qbd_orders._ItemFinder(records)
    record_ids = {r.pk for r in records}
    candidates, kept = [], 0
    for pb in PriceBookItem.objects.all().order_by("name"):
        if pb.qbd_item_id in record_ids:
            kept += 1
            continue
        rec, _how = finder.find(pb.name)
        if (rec is not None and _how in ("Same name", "Looks the same")) or _similar(pb.name, records):
            kept += 1
            continue
        candidates.append(pb)
    return candidates, kept


def batches():
    """Likely imports, newest first: [{start, end, count, active, key}] where key is what the page sends back to pick it."""
    rows = list(PriceBookItem.objects.order_by("created_at").values_list("created_at", "active"))
    groups, current = [], []
    for when, active in rows:
        if current and when - current[-1][0] > BATCH_GAP:
            groups.append(current)
            current = []
        current.append((when, active))
    if current:
        groups.append(current)
    out = []
    for g in groups:
        if len(g) >= MIN_BATCH:
            out.append({"start": g[0][0], "end": g[-1][0], "count": len(g), "active": sum(1 for _w, a in g if a), "key": f"{g[0][0].isoformat()}|{g[-1][0].isoformat()}"})
    return sorted(out, key=lambda b: b["start"], reverse=True)


def batch_items(key):
    try:
        start, end = (datetime.fromisoformat(part) for part in (key or "").split("|"))
    except ValueError:
        raise CleanupError("Pick one of the imports in the list.")
    items = list(PriceBookItem.objects.filter(created_at__gte=start, created_at__lte=end).order_by("name"))
    if not items:
        raise CleanupError("That import no longer has any items.")
    return items


def hidden_items():
    return list(PriceBookItem.objects.filter(active=False).order_by("name"))


def scope_items(kind, header="", batch="", item_type=""):
    """-> (items, note) for a scope chosen on the page."""
    if kind == "header":
        items, kept = not_under_header(header, item_type)
        what = " and ".join(x for x in ((f"of type {item_type}" if item_type else ""), (f'under "{header.strip()}"' if header.strip() else "")) if x)
        return items, f"{kept} price book item{'s' if kept != 1 else ''} match a QuickBooks item {what} (same name, a very similar name, or already matched) and are kept."
    if kind == "batch":
        return batch_items(batch), ""
    if kind == "hidden":
        return hidden_items(), ""
    raise CleanupError("Choose what to look at first.")


# --- the preview ----------------------------------------------------------------------------------------------------------------------------------
def preview(items):
    used = use_counts()
    in_use = [pb for pb in items if used.get(pb.pk)]
    return {
        "total": len(items), "visible": sum(1 for pb in items if pb.active), "hidden": sum(1 for pb in items if not pb.active),
        "in_use": len(in_use), "deletable": len(items) - len(in_use),
        "sample": [{"item": pb, "uses": used.get(pb.pk, 0)} for pb in items[:SAMPLE]],
        "in_use_sample": [{"item": pb, "uses": used[pb.pk]} for pb in in_use[:10]],
    }


# --- the actions ----------------------------------------------------------------------------------------------------------------------------------
def _log(user, text):
    ChangeLog.objects.create(user=user if getattr(user, "pk", None) else None, who=qbd._who(user), action=ChangeLog.Action.CHANGED, model="pricebookitem", label="Price book",
                             object_id=None, object_repr="Price book clean-up", changes=[{"field": "Note", "old": "", "new": text[:900]}])


def _may(user, need_delete=False):
    from django.core.exceptions import PermissionDenied

    from .roles import is_executive
    perms = ("core.change_pricebookitem",) + (("core.delete_pricebookitem",) if need_delete else ())
    if is_executive(user) or not all(user.has_perm(p) for p in perms):
        raise PermissionDenied


@transaction.atomic
def hide(user, ids):
    """Switch the items off (reversible). Returns how many were visible before."""
    _may(user)
    n = PriceBookItem.objects.filter(pk__in=ids, active=True).update(active=False, updated_at=timezone.now())
    _log(user, f"{n} price book item{'s' if n != 1 else ''} hidden (switched off) by the clean-up.")
    return n


@transaction.atomic
def show(user, ids):
    """Bring hidden items back."""
    _may(user)
    n = PriceBookItem.objects.filter(pk__in=ids, active=False).update(active=True, updated_at=timezone.now())
    _log(user, f"{n} price book item{'s' if n != 1 else ''} shown again by the clean-up.")
    return n


@transaction.atomic
def delete_unused(user, ids):
    """Permanently delete the items that nothing uses. Returns (deleted, skipped because something uses them)."""
    _may(user, need_delete=True)
    used = use_counts()
    unused = [pk for pk in ids if not used.get(pk)]
    names = list(PriceBookItem.objects.filter(pk__in=unused).values_list("name", flat=True)[:5])
    deleted = PriceBookItem.objects.filter(pk__in=unused).delete()[0]
    skipped = len(ids) - len(unused)
    _log(user, f"{deleted} price book item{'s' if deleted != 1 else ''} deleted by the clean-up ({', '.join(names)}{' ...' if deleted > len(names) else ''}); {skipped} skipped because they are in use.")
    return deleted, skipped
