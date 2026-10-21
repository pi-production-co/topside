"""
Job material lists: what one job needs (shingles, underlayment, pipe boots...), kept before and alongside the orders to suppliers.

The office edits the list and checks items off (the warehouse manager tracks materials); crews with a visit on the job see it
read-only. A list can start from a template (Setup > Material list templates, copied so later edits never change a started job)
or from the job's estimate. Descriptions may hold {shingle} and {fixture}, filled in from the list's two colors.

No HTML in here, so it can be unit-tested.
"""
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from . import photos
from .models import UNIT_SHORT, Estimate, MaterialList, MaterialListItem, MaterialTemplate, PriceBookItem

MATERIAL_CATEGORIES = [c for c in PriceBookItem.Category.values if c not in ("labor", "other")]


class MaterialListError(Exception):
    """A change that is not allowed. The message is shown to the person as-is."""


# ---- who may do what ------------------------------------------------------------
def can_view(user, job):
    return user.has_perm("core.view_materiallist") or user.has_perm("core.change_materiallist") or photos.works_on(user, job)


def can_edit(user):
    return user.has_perm("core.change_materiallist") and user.has_perm("core.add_materiallistitem")


def can_check(user):
    return user.has_perm("core.change_materiallistitem")


# ---- text -----------------------------------------------------------------------
def fill(text, ml):
    """Put the job's colors where {shingle} and {fixture} are. A missing color shows as [shingle color] so it is noticed."""
    text = text or ""
    return text.replace("{shingle}", (ml.shingle_color or "").strip() or "[shingle color]").replace("{fixture}", (ml.fixture_color or "").strip() or "[fixture color]")


def qty_text(q):
    s = f"{Decimal(q):f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def parse_qty(raw, default=None):
    try:
        q = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return default
    if q < 0 or q > Decimal("99999999"):
        return default
    return q.quantize(Decimal("0.01"))


# ---- building -------------------------------------------------------------------
def get_list(job):
    return MaterialList.objects.filter(job=job).first()


def get_or_create_list(job):
    return MaterialList.objects.get_or_create(job=job)[0]


def _next_sort(ml):
    last = ml.items.order_by("-sort_order").values_list("sort_order", flat=True).first()
    return (last or 0) + 1


def add_item(ml, description="", quantity=1, unit="", note="", price_book_item=None):
    description = (description or "").strip()[:300]
    if not description and not price_book_item:
        raise MaterialListError("Type what the item is, or pick one from the price book.")
    return MaterialListItem.objects.create(
        material_list=ml, price_book_item=price_book_item, description=description, quantity=quantity, unit=(unit or "").strip()[:20],
        note=(note or "").strip()[:200], sort_order=_next_sort(ml),
    )


@transaction.atomic
def add_from_template(job, template):
    if not template.active:
        raise MaterialListError("That template is switched off.")
    items = list(template.items.all())
    if not items:
        raise MaterialListError("That template has no items yet. Add some under Setup > Material list templates.")
    ml = get_or_create_list(job)
    start = _next_sort(ml)
    MaterialListItem.objects.bulk_create([
        MaterialListItem(material_list=ml, price_book_item=i.price_book_item, description=i.description, quantity=i.quantity, unit=i.unit, note=i.note, sort_order=start + n)
        for n, i in enumerate(items)
    ])
    return ml, len(items)


def estimate_for_materials(job):
    """The accepted estimate if there is one, else the newest one still in play, else the newest of all."""
    ests = list(Estimate.objects.filter(job=job).order_by("-version", "-id"))
    for pick in (
        lambda e: e.status == Estimate.Status.ACCEPTED,
        lambda e: e.status in (Estimate.Status.DRAFT, Estimate.Status.SENT),
        lambda e: True,
    ):
        found = [e for e in ests if pick(e)]
        if found:
            return found[0]
    return None


@transaction.atomic
def add_from_estimate(job):
    """Copy the estimate's material lines (price-book items that are not labor or 'other') onto the list. Items already on the list are skipped."""
    est = estimate_for_materials(job)
    if not est:
        raise MaterialListError("This job has no estimate to copy from.")
    lines = [ln for ln in est.lines.select_related("price_book_item") if ln.price_book_item_id and ln.price_book_item.category in MATERIAL_CATEGORIES]
    if not lines:
        raise MaterialListError("The estimate has no material lines from the price book to copy. Add items by hand or start from a template.")
    ml = get_or_create_list(job)
    have = {(i.description or "").strip().lower() for i in ml.items.all()}
    start = _next_sort(ml)
    new = []
    for ln in lines:
        desc = (ln.description or ln.price_book_item.name).strip()
        if desc.lower() in have:
            continue
        have.add(desc.lower())
        new.append(MaterialListItem(material_list=ml, price_book_item=ln.price_book_item, description=desc, quantity=ln.quantity,
                                    unit=UNIT_SHORT.get(ln.price_book_item.unit, ln.price_book_item.unit), sort_order=start + len(new)))
    MaterialListItem.objects.bulk_create(new)
    return ml, len(new), est


# ---- reading --------------------------------------------------------------------
def progress(ml):
    items = list(ml.items.all()) if ml else []
    checked = sum(1 for i in items if i.checked_at)
    return {"total": len(items), "checked": checked, "complete": bool(items) and checked == len(items)}


def summary(job):
    ml = get_list(job)
    p = progress(ml)
    return {"exists": bool(ml), **p}


def rows(ml):
    out = []
    for i in ml.items.select_related("checked_by", "order"):
        who = ""
        if i.checked_by_id:
            who = i.checked_by.get_full_name() or i.checked_by.get_username()
        out.append({"id": i.pk, "raw": i.description, "text": fill(i.description, ml), "qty": qty_text(i.quantity), "unit": i.unit, "note": i.note,
                    "checked": i.checked, "po": i.order.po_number if i.order_id else "", "who": who, "when": timezone.localtime(i.checked_at) if i.checked_at else None})
    return out


# ---- checking off ---------------------------------------------------------------
def check(item, checked, user, now=None):
    now = now or timezone.now()
    if bool(item.checked_at) != bool(checked):
        item.checked_at = now if checked else None
        item.checked_by = user if (checked and getattr(user, "pk", None)) else None
        item.save(update_fields=["checked_at", "checked_by"])
    return progress(item.material_list)


# ---- purchase orders ------------------------------------------------------------
def can_order(user):
    return user.has_perm("core.add_materialorder") and user.has_perm("core.add_materialorderline")


def can_see_orders(user):
    return user.has_perm("core.view_materialorder") or user.has_perm("core.change_materialorder")


def can_change_orders(user):
    return user.has_perm("core.change_materialorder")


def unordered(ml):
    return [i for i in ml.items.all() if not i.order_id]


@transaction.atomic
def create_order(job, supplier, item_ids, delivery_date=None, delivery_window="", user=None):
    """Put the chosen list lines on a new draft purchase order with the next PO number."""
    from . import po_numbers
    from .models import MaterialOrder, MaterialOrderLine
    ml = get_list(job)
    if ml is None:
        raise MaterialListError("This job has no material list yet.")
    items = [i for i in ml.items.select_for_update() if i.pk in set(item_ids) and not i.order_id]
    if not items:
        raise MaterialListError("Tick at least one line that is not already on a purchase order.")
    if supplier is None:
        raise MaterialListError("Pick the supplier.")
    order = MaterialOrder.objects.create(
        job=job, supplier=supplier, po_number=po_numbers.claim(), delivery_date=delivery_date, delivery_window=(delivery_window or "")[:50],
        delivery_note=ml.delivery_note)
    for i in items:
        MaterialOrderLine.objects.create(order=order, price_book_item=i.price_book_item, description=fill(i.description, ml)[:300],
                                         quantity=i.quantity, unit=i.unit, unit_cost_cents=i.price_book_item.cost_cents if i.price_book_item_id else 0)
        i.order = order
        i.save(update_fields=["order"])
    return order


STATUS_STEPS = {"placed": "Placed", "confirmed": "Confirmed", "delivered": "Delivered", "draft": "Draft"}


def set_status(order, status, user=None):
    """Move an order along. Placed, confirmed and delivered are timestamped (and delivered remembers who); going back clears the later stamps."""
    if status not in STATUS_STEPS:
        raise MaterialListError("That is not a status.")
    now = timezone.now()
    order.status = status
    if status == "placed" and not order.placed_at:
        order.placed_at = now
    if status == "confirmed" and not order.confirmed_at:
        order.confirmed_at = now
    if status == "delivered":
        order.delivered_at = order.delivered_at or now
        order.delivered_by = user if getattr(user, "pk", None) else order.delivered_by
    else:
        order.delivered_at = None
        order.delivered_by = None
    if status == "draft":
        order.confirmed_at = None
    order.save(update_fields=["status", "placed_at", "confirmed_at", "delivered_at", "delivered_by", "updated_at"])
    return order
