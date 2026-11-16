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
