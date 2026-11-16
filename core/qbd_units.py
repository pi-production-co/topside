"""
QuickBooks Desktop units of measure, for purchase order lines (r321).

QuickBooks only accepts a line's unit in the U/M column when the line's ITEM has a unit set (Lists > Unit of Measure Set List) and the unit is one of the set's units
(error 3210 otherwise). So Topside:
  * reads every unit set and each item's set from QuickBooks (the read-only check),
  * sends a line's unit in the U/M column only when it fits the item's set, and otherwise leaves it in the description, so an order never fails over a unit,
  * lets an owner say which QuickBooks unit one of our own spellings means ("bnd" -> "Bundle"); a spelling that is not listed is matched by name or abbreviation.
"""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.utils import timezone

from . import qbd
from .models import MaterialOrderLine, QbdRecord, QbdUnitMap


def norm(text):
    """Compare units loosely: case, dots, spaces and a plural s do not matter (Rolls = roll = ROLL., sq. = sq)."""
    t = " ".join((text or "").lower().replace(".", " ").split())
    return t[:-1] if len(t) > 2 and t.endswith("s") else t


def set_units(rec):
    """The units of one unit set record: [(name, abbreviation)]."""
    out = []
    for line in (rec.units or "").splitlines():
        name, _, abbr = line.partition("|")
        if name.strip():
            out.append((name.strip(), abbr.strip()))
    return out


class Context:
    """Everything needed to settle units for one batch of lines, read once: the unit sets by name and our own spellings."""

    def __init__(self):
        self.sets = {r.name.lower(): set_units(r) for r in QbdRecord.objects.filter(kind="unitset", active=True)}
        self.maps = {m.unit: m.qb_unit for m in QbdUnitMap.objects.all()}

    def unit_for(self, item, text):
        """The QuickBooks unit name for a line's unit on this item, or '' when it does not fit (then the unit stays in the description)."""
        text = (text or "").strip()
        units = self.sets.get((getattr(item, "unit_set", "") or "").lower(), [])
        if not text or not units:
            return ""
        mapped = self.maps.get(norm(text))
        for candidate in ([mapped] if mapped else []) + [text]:
            for name, abbr in units:
                if norm(candidate) in (norm(name), norm(abbr)):
                    return name[:31]
        return ""

    def all_unit_names(self):
        return sorted({name for units in self.sets.values() for name, _a in units}, key=str.lower)

    def names_anywhere(self, text):
        """True when a unit of that name or abbreviation exists in some set (so most items of that set would take it)."""
        n = norm(self.maps.get(norm(text)) or text)
        return any(n in (norm(name), norm(abbr)) for units in self.sets.values() for name, abbr in units)


def used_units(days=90, today=None):
    """The units typed on recent order lines: [{unit, lines, mapped, found}], most used first. Feeds the Units card on the Material items page."""
    today = today or timezone.localdate()
    counts = {}
    for text in MaterialOrderLine.objects.filter(order__created_at__date__gte=today - timedelta(days=days)).exclude(unit="").values_list("unit", flat=True):
        counts[text.strip()] = counts.get(text.strip(), 0) + 1
    ctx = Context()
    rows = [{"unit": u, "lines": n, "mapped": ctx.maps.get(norm(u), ""), "found": ctx.names_anywhere(u)} for u, n in counts.items()]
    rows.sort(key=lambda r: (-r["lines"], r["unit"].lower()))
    return rows, ctx.all_unit_names()


def set_map(user, unit, qb_unit):
    """Owner: say which QuickBooks unit one of our spellings means. An empty qb_unit removes the entry (back to matching by name)."""
    from .qbd_orders import _need_owner
    _need_owner(user)
    key, qb_unit = norm(unit), (qb_unit or "").strip()
    if not key:
        raise ValidationError("Which unit?")
    if not qb_unit:
        QbdUnitMap.objects.filter(unit=key).delete()
        qbd._log(user, f'Unit "{unit.strip()}" is matched to QuickBooks units by name again.')
        return
    if qb_unit not in Context().all_unit_names():
        raise ValidationError("That is not a unit in any of QuickBooks' unit sets. Run the read-only check on the QuickBooks link page, then try again.")
    QbdUnitMap.objects.update_or_create(unit=key, defaults={"qb_unit": qb_unit})
    qbd._log(user, f'Unit "{unit.strip()}" now means the QuickBooks unit "{qb_unit}".')


# ---- giving an item a unit set in QuickBooks ----------------------------------------------------------------------------------------------------
# An item with no unit set cannot take a unit on a purchase order. This changes the item in QuickBooks (only ever blank -> a set, never one set -> another, which QuickBooks
# treats as a conversion), one request per item, through qbd.enqueue_write like every other change: owner only, and only while "Allow changes to QuickBooks" is on.
MOD_TAGS = {"NonInventory": "ItemNonInventoryMod", "Inventory": "ItemInventoryMod", "Service": "ItemServiceMod"}      # item types that have a unit set and can be changed this way
JOB = "item_unitset"


def settable(rec):
    return bool(rec is not None and rec.kind == "item" and rec.active and not rec.unit_set and rec.detail in MOD_TAGS and rec.edit_sequence)


def unit_sets():
    return list(QbdRecord.objects.filter(kind="unitset", active=True).order_by("name"))


def _waiting_ids():
    import re
    ids = set()
    for body in qbd.QbdJob.objects.filter(kind=JOB, status__in=["queued", "sent"]).values_list("body", flat=True):
        m = re.search(r"<ListID>([^<]+)</ListID>", body)
        if m:
            ids.add(m.group(1))
    return ids


def queue_item_set(user, item_pk, set_pk):
    """Queue 'this item uses that unit set'. Raises ValidationError with a plain reason."""
    from xml.sax.saxutils import escape
    from .qbd_orders import _need_owner
    _need_owner(user)
    item = QbdRecord.objects.filter(pk=item_pk, kind="item").first()
    uset = QbdRecord.objects.filter(pk=set_pk, kind="unitset", active=True).first()
    if uset is None:
        raise ValidationError("Pick a unit set first.")
    if item is None or not settable(item):
        raise ValidationError(f'{item.full_name if item else "That item"} cannot be given a unit set from here (it has one already, is not a kind of item that takes one, or needs the read-only check run again).')
    if item.list_id in _waiting_ids():
        raise ValidationError(f"{item.full_name} is already waiting to be changed.")
    tag = MOD_TAGS[item.detail]

    def body(pk):
        return (f'<{tag}Rq requestID="{pk}"><{tag}><ListID>{escape(item.list_id)}</ListID><EditSequence>{escape(item.edit_sequence)}</EditSequence>'
                f"<UnitOfMeasureSetRef><ListID>{escape(uset.list_id)}</ListID></UnitOfMeasureSetRef></{tag}></{tag}Rq>")
    job = qbd.enqueue_write(JOB, body, user)
    qbd._log(user, f'Asked QuickBooks to give item {item.full_name} the unit set "{uset.name}".')
    return job


def queue_all(user, set_pk, expect):
    """The same for every matched price book item that has no unit set. `expect` is the count the owner saw, so a list that changed meanwhile is not applied blindly."""
    from .qbd_orders import _need_owner
    _need_owner(user)
    items = unset_items()
    if len(items) != int(expect or 0):
        raise ValidationError(f"The list changed: it is now {len(items)} item{'s' if len(items) != 1 else ''}. Look at it again, then choose.")
    if not items:
        raise ValidationError("Every matched item that can have a unit set already has one.")
    done = 0
    for item in items:
        queue_item_set(user, item.pk, set_pk)
        done += 1
    return done


def unset_items():
    """The QuickBooks items that price book materials are matched to and that have no unit set, so they cannot take a unit on a purchase order."""
    from .models import PriceBookItem
    waiting = _waiting_ids()
    matched = set(PriceBookItem.objects.filter(active=True, qbd_item__isnull=False).values_list("qbd_item_id", flat=True))
    recs = [r for r in QbdRecord.objects.filter(pk__in=matched) if settable(r) and r.list_id not in waiting]
    return sorted(recs, key=lambda r: r.full_name.lower())


def record_answer(job, rs):
    """QuickBooks made the change: keep its new edit sequence and the item's set, so the page and later orders are right without waiting for the next read."""
    ret = next((e for e in rs if e.tag.endswith("Ret")), None)
    if ret is None:
        return
    rec = QbdRecord.objects.filter(kind="item", list_id=ret.findtext("ListID", "")).first()
    if rec is None:
        return
    rec.edit_sequence = ret.findtext("EditSequence", rec.edit_sequence)[:40]
    rec.unit_set = ret.findtext("UnitOfMeasureSetRef/FullName", "")[:120] or rec.unit_set
    rec.save(update_fields=["edit_sequence", "unit_set", "updated_at"])


def recent_changes(n=8):
    """The last few of these changes with how they went: [{item, status, error}]."""
    import re
    rows = []
    for j in qbd.QbdJob.objects.filter(kind=JOB).order_by("-id")[:n]:
        m = re.search(r"<ListID>([^<]+)</ListID>", j.body)
        rec = QbdRecord.objects.filter(kind="item", list_id=m.group(1)).first() if m else None
        rows.append({"item": rec.full_name if rec else (m.group(1) if m else "?"), "status": j.get_status_display(), "error": j.error})
    return rows
