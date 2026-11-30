"""
QuickBooks Desktop: send Topside's Material orders as purchase orders (r315). Design: docs/DESIGN_QBD_PURCHASE_ORDERS.md.

Same safety rules as the invoice push (core/qbd_invoices.py):
  * Only through qbd.enqueue_write, so nothing happens unless an owner has switched "Allow changes to QuickBooks" on.
  * Only orders that were placed from Topside (never a draft, never one that came from QuickBooks), for a supplier matched to a QuickBooks vendor and a job matched to a
    QuickBooks customer:job, and never one placed before the "since" date the owner picks.
  * One QbdOrderPush row per order. After a refusal it can be sent again; after "the answer never came back" nobody can send it again until a person has looked in QuickBooks.
  * Vendor, customer:job and items go by their QuickBooks ListID, never by name.
What is different from invoices:
  * Prices are NOT required. Orders usually go to the supplier unpriced; a line with no cost is sent with a quantity only.
  * Each line needs a QuickBooks item. A price book material is matched to an item once (QuickBooks > Material items); a line typed in by hand uses the optional
    "typed-in lines" item chosen on the QuickBooks settings page.
  * Topside never changes or closes a purchase order in QuickBooks: the accountant's bill does that. A later change to the order is only noticed (fingerprint, which ignores costs).
"""
import hashlib
import json
import logging
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from xml.sax.saxutils import escape

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import po_numbers, qbd, qbd_invoices, qbd_match, qbd_settings, qbd_units
from .qbd_settings import type_label
from .models import MaterialOrder, MaterialOrderLine, PriceBookItem, QbdLink, QbdMatch, QbdOrderPush, QbdPush, QbdRecord

log = logging.getLogger(__name__)

SENDABLE = (MaterialOrder.Status.PLACED, MaterialOrder.Status.CONFIRMED, MaterialOrder.Status.PARTIAL, MaterialOrder.Status.DELIVERED)
MAX_PER_SEND = 25
MAX_PO_NUMBER = 11                       # QuickBooks' limit on a purchase order number (to be confirmed on the test file; see docs/TEST_QBD_PURCHASE_ORDERS.md)
ITEM_TYPES = qbd_settings.ITEM_TYPES


# --- what the order resolves to in QuickBooks -------------------------------------------------------------------------------------------------
def matched_vendor(supplier):
    m = QbdMatch.objects.filter(supplier=supplier, confirmed=True, rejected=False, record__kind="vendor", record__active=True).select_related("record").first()
    return m.record if m else None


def placed_day(order):
    return timezone.localdate(order.placed_at) if order.placed_at else timezone.localdate(order.created_at)


def item_for(line, lk):
    """The QuickBooks item a line is bought as, or None. A price book material needs its own match; a typed-in line uses the settings page's item."""
    pb = line.price_book_item
    rec = pb.qbd_item if pb is not None else lk.po_item
    return rec if rec is not None and rec.active else None


def _name(line):
    return (line.description or (line.price_book_item.name if line.price_book_item_id else "") or "A line").strip()[:60]


def line_text(line, with_unit=True):
    """The line's description for QuickBooks: the text, its color, and (unless the unit goes in the U/M column) the unit in brackets."""
    text = (line.description or (line.price_book_item.name if line.price_book_item_id else "") or "Material").strip()
    if line.color and line.color.lower() not in text.lower():
        text += f" - {line.color.strip()}"
    if with_unit and line.unit:
        text += f" ({line.unit.strip()})"
    return text[:4000]


def fingerprint(order, lk=None):
    """A hash of what the supplier was asked for. Costs are left out on purpose: they usually arrive after the order was sent."""
    lk = lk or qbd.link()
    parts = [str(order.supplier_id), order.delivery_date.isoformat() if order.delivery_date else ""]
    for ln in order.lines.all().order_by("pk"):
        rec = item_for(ln, lk)
        parts.append("|".join([ln.description or "", ln.color or "", ln.unit or "", f"{Decimal(ln.quantity):.2f}", rec.list_id if rec else ""]))
    return hashlib.sha1("\n".join(parts).encode()).hexdigest()


def snapshot(order, lk=None):
    """What an order asks the supplier for, as a dict: the expected date and each line (its Topside id, text, quantity, unit, QuickBooks item). Saved when the order is sent, so a later update
    can show a before and after, and pair each line with the line QuickBooks made."""
    lk = lk or qbd.link()
    lines = []
    for ln in order.lines.select_related("price_book_item", "price_book_item__qbd_item").order_by("pk"):
        rec = item_for(ln, lk)
        lines.append({"pk": ln.pk, "text": line_text(ln, with_unit=False), "unit": ln.unit or "", "qty": _qty(Decimal(ln.quantity)), "item": rec.list_id if rec else ""})
    return {"expected": order.delivery_date.isoformat() if order.delivery_date else "", "lines": lines}


def blocked(order, since=None, lk=None):
    """Why this order cannot be sent right now, in words for the office; '' when it can."""
    lk = lk or qbd.link()
    try:
        push = order.qbd_push
    except QbdOrderPush.DoesNotExist:
        push = None
    if push is not None:
        if push.outcome == QbdPush.Outcome.POSTED:
            return "Already in QuickBooks."
        if push.outcome == QbdPush.Outcome.WAITING:
            return "On its way to QuickBooks."
        if push.outcome == QbdPush.Outcome.UNKNOWN:
            return "QuickBooks never confirmed this one. Look for it in QuickBooks first."
        if push.outcome == QbdPush.Outcome.MANUAL:
            return "Entered by hand in QuickBooks."
    if order.status not in SENDABLE:
        return "Not placed yet."
    if order.source_ref:
        return "This order came from QuickBooks."
    if len(order.po_number or "") > MAX_PO_NUMBER:
        return f"The PO number is longer than {MAX_PO_NUMBER} characters, which QuickBooks does not accept."
    lines = list(order.lines.select_related("price_book_item", "price_book_item__qbd_item").order_by("pk"))
    if not lines:
        return "Nothing on the order."
    if any(Decimal(ln.quantity) <= 0 for ln in lines):
        return "A line has no quantity."
    if since and placed_day(order) < since:
        return "Placed before the start date."
    if matched_vendor(order.supplier) is None:
        return f'The supplier "{order.supplier.name}" is not matched to a QuickBooks vendor (QuickBooks > Match).'
    if qbd_invoices.matched_record(order.job) is None:
        return "The job is not matched to a QuickBooks customer:job."
    missing = [ln for ln in lines if item_for(ln, lk) is None]
    if missing:
        first = missing[0]
        more = f" (and {len(missing) - 1} more)" if len(missing) > 1 else ""
        if first.price_book_item_id:
            return f'"{_name(first)}" is not matched to a QuickBooks item (QuickBooks > Material items){more}.'
        return f'"{_name(first)}" is typed in, not from the price book, and no item is chosen for typed-in lines on the QuickBooks settings page{more}.'
    return ""


# --- the request -------------------------------------------------------------------------------------------------------------------------------
def _money(cents):
    return f"{Decimal(cents) / 100:.2f}"


def _qty(value):
    return f"{Decimal(value).normalize():f}"


def _lines_xml(order, lk, customer):
    out = []
    units = qbd_units.Context() if lk.send_units else None
    for ln in order.lines.select_related("price_book_item", "price_book_item__qbd_item").order_by("pk"):
        item = item_for(ln, lk)
        qty = Decimal(ln.quantity)
        unit = units.unit_for(item, ln.unit) if units else ""      # only a unit that is in the item's QuickBooks unit set goes in the U/M column; any other stays in the description
        body = f"<ItemRef><ListID>{escape(item.list_id)}</ListID></ItemRef><Desc>{escape(line_text(ln, with_unit=not unit))}</Desc><Quantity>{_qty(qty)}</Quantity>"
        if unit:
            body += f"<UnitOfMeasure>{escape(unit)}</UnitOfMeasure>"
        if ln.unit_cost_cents:                                  # unpriced lines go with a quantity only; the supplier's prices come back later
            total = (qty * ln.unit_cost_cents).quantize(Decimal(1), rounding=ROUND_HALF_UP)
            body += f"<Rate>{_money(ln.unit_cost_cents)}</Rate><Amount>{_money(total)}</Amount>"
        body += f"<CustomerRef><ListID>{escape(customer.list_id)}</ListID></CustomerRef>"
        out.append(f"<PurchaseOrderLineAdd>{body}</PurchaseOrderLineAdd>")
    return "".join(out)


def priced_total_cents(order):
    return sum(int((Decimal(ln.quantity) * ln.unit_cost_cents).quantize(Decimal(1), rounding=ROUND_HALF_UP)) for ln in order.lines.all() if ln.unit_cost_cents)


def body_for(order, pk, lk):
    """The qbXML request. Element order is the order QuickBooks requires."""
    vendor = matched_vendor(order.supplier)
    customer = qbd_invoices.matched_record(order.job)
    expected = f"<ExpectedDate>{order.delivery_date.isoformat()}</ExpectedDate>" if order.delivery_date else ""
    memo = escape(f"Made by Topside: materials for job {order.job.job_number}")
    return (f'<PurchaseOrderAddRq requestID="{pk}"><PurchaseOrderAdd><VendorRef><ListID>{escape(vendor.list_id)}</ListID></VendorRef>'
            f"<TxnDate>{placed_day(order).isoformat()}</TxnDate><RefNumber>{escape(order.po_number)}</RefNumber>{expected}<Memo>{memo}</Memo>"
            f"{_lines_xml(order, lk, customer)}</PurchaseOrderAdd></PurchaseOrderAddRq>")


def send(order, user=None, since=None):
    """Queue one order. Raises ValidationError with a plain reason when it must not be sent."""
    lk = qbd.link()
    order = MaterialOrder.objects.select_related("job", "supplier").get(pk=order.pk)               # fresh, so a stale copy cannot hide an earlier send
    why = blocked(order, since, lk)
    if why:
        raise ValidationError(why)
    with transaction.atomic():
        if not order.po_number:
            order.po_number = po_numbers.claim()
            order.save(update_fields=["po_number", "updated_at"])
        if len(order.po_number) > MAX_PO_NUMBER:
            raise ValidationError(f"The PO number is longer than {MAX_PO_NUMBER} characters, which QuickBooks does not accept.")
        push, _ = QbdOrderPush.objects.select_for_update().get_or_create(order=order)
        if push.outcome == QbdPush.Outcome.POSTED:
            raise ValidationError("Already in QuickBooks.")
        job = qbd.enqueue_write("po_add", lambda pk: body_for(order, pk, lk), user)
        push.job, push.outcome, push.error, push.requested_by = job, QbdPush.Outcome.WAITING, "", user
        push.amount_cents, push.ref_number, push.fingerprint = priced_total_cents(order), order.po_number, fingerprint(order, lk)
        push.snapshot = json.dumps(snapshot(order, lk))
        push.save()
    return push


def reset(push, user=None):
    """After 'the answer never came back', a person has checked QuickBooks and the PO is not there: allow sending again."""
    if push.outcome not in (QbdPush.Outcome.UNKNOWN, QbdPush.Outcome.REFUSED):
        raise ValidationError("Only a send that did not happen can be reset.")
    push.delete()


def answer_lines(ret):
    """What QuickBooks made of each line of the purchase order it just created: [{id, item, desc, qty, rate, amount, customer}]. The line ids are what a later update needs."""
    out = []
    for ln in ret.findall("PurchaseOrderLineRet"):
        out.append({"id": ln.findtext("TxnLineID", "") or "", "item": ln.findtext("ItemRef/ListID", "") or "", "desc": (ln.findtext("Desc", "") or "")[:200],
                    "qty": ln.findtext("Quantity", "") or "", "rate": ln.findtext("Rate", "") or "", "amount": ln.findtext("Amount", "") or "",
                    "customer": ln.findtext("CustomerRef/ListID", "") or ""})
    return out


def record_answer(job, rs):
    """QuickBooks said yes to a PurchaseOrderAdd. Remember its id (and the EditSequence a later update would need)."""
    ret = next((e for e in rs if e.tag == "PurchaseOrderRet"), None)
    txn = ret.findtext("TxnID", "") if ret is not None else ""
    if not txn:
        raise qbd.QbdError("QuickBooks answered but did not say which purchase order it made.")
    QbdOrderPush.objects.filter(job=job).update(outcome=QbdPush.Outcome.POSTED, txn_id=txn[:40], edit_sequence=(ret.findtext("EditSequence", "") or "")[:40],
                                               posted_at=timezone.now(), error="", ref_number=(ret.findtext("RefNumber", "") or "")[:20],
                                               line_ids=json.dumps(answer_lines(ret)))


def record_failure(job, message, was_sent):
    """A write job failed. 'Refused' only when we are certain nothing was made."""
    certain = (not was_sent) or message.startswith("QuickBooks said")
    QbdOrderPush.objects.filter(job=job).exclude(outcome=QbdPush.Outcome.POSTED).update(
        outcome=QbdPush.Outcome.REFUSED if certain else QbdPush.Outcome.UNKNOWN, error=message[:500])


def status_text(order):
    """One line for the order's own page, or '' when it was never sent."""
    try:
        push = order.qbd_push
    except QbdOrderPush.DoesNotExist:
        return ""
    if push.outcome == QbdPush.Outcome.POSTED:
        text = f"In QuickBooks as PO {push.ref_number or order.po_number}, sent {push.posted_at:%b} {push.posted_at.day}."
        if push.fingerprint and push.fingerprint != fingerprint(order):
            text += " Changed since it was sent: an owner can use Update in QuickBooks on the Purchase orders page, or update it there by hand."
        upd = push.updates.first()
        if upd is not None and upd.outcome == QbdPush.Outcome.WAITING:
            text += " An update is on its way to QuickBooks."
        return text
    if push.outcome == QbdPush.Outcome.WAITING:
        return "On its way to QuickBooks."
    if push.outcome == QbdPush.Outcome.REFUSED:
        return f"QuickBooks did not make it: {push.error}"
    if push.outcome == QbdPush.Outcome.MANUAL:
        return "Entered by hand in QuickBooks (marked on the Purchase orders page)."
    return "QuickBooks never confirmed this one. Look in QuickBooks before sending again."


# --- matching materials (price book items) to QuickBooks items ------------------------------------------------------------------------------------
def item_records():
    return QbdRecord.objects.filter(kind="item", active=True, detail__in=ITEM_TYPES)


def _need_owner(user):
    if not user.has_perm("core.change_qbdlink"):
        raise PermissionDenied


class _ItemFinder:
    """Finds the QuickBooks item with the same or a very similar name. QuickBooks items are often 'Parent:Child' (Shingles:Landmark), so both the
    full name and the short name are compared."""

    def __init__(self, records):
        sq, nm = qbd_match._squash, qbd_match.norm
        self.by_exact, self.by_norm = {}, {}
        for r in records:
            for text in (r.full_name, r.name):
                if text:
                    self.by_exact.setdefault(sq(text).lower(), r)
                    self.by_norm.setdefault(nm(text), r)
        self.index = qbd_match._Index(records)

    def find(self, name):
        hit = self.by_exact.get(qbd_match._squash(name).lower())
        if hit:
            return hit, "Same name"
        hit = self.by_norm.get(qbd_match.norm(name))
        if hit:
            return hit, "Looks the same"
        maybes = self.index.maybe([qbd_match._squash(name)])
        return (maybes[0], "Might be") if maybes else (None, "")


def materials(show="todo", days=120, today=None):
    """Price book materials for the Material items page: [{item, used, current, suggestion, how}]. 'todo' = not matched yet; 'all' includes matched ones.
    Materials on recent orders come first. A suggestion is the QuickBooks item with the same or a very similar name."""
    today = today or timezone.localdate()
    used = {}
    for pk in MaterialOrderLine.objects.filter(price_book_item__isnull=False, order__created_at__date__gte=today - timedelta(days=days)).values_list("price_book_item_id", flat=True):
        used[pk] = used.get(pk, 0) + 1
    records = list(item_records())
    finder = _ItemFinder(records) if records else None
    rows = []
    for pb in PriceBookItem.objects.filter(active=True).select_related("qbd_item").order_by("category", "name"):
        current = pb.qbd_item if pb.qbd_item_id and pb.qbd_item.active else None
        if current is not None and show != "all":
            continue
        suggestion, how = None, ""
        if current is None and finder is not None:
            suggestion, how = finder.find(pb.name)
        rows.append({"item": pb, "used": used.get(pb.pk, 0), "current": current, "suggestion": suggestion, "how": how,
                     "current_type": type_label(current.detail) if current else "", "current_set": current.unit_set if current else "", "suggestion_type": type_label(suggestion.detail) if suggestion else ""})
    rows.sort(key=lambda r: (r["current"] is not None, -r["used"], r["item"].category, r["item"].name.lower()))
    return rows


def set_item(user, price_book_id, record_id):
    """Match one material to a QuickBooks item (or clear it with an empty record_id)."""
    _need_owner(user)
    pb = PriceBookItem.objects.get(pk=price_book_id)
    rec = None
    if record_id:
        rec = item_records().filter(pk=record_id).first()
        if rec is None:
            raise ValidationError("That is not one of QuickBooks' items for purchase orders.")
    pb.qbd_item = rec
    pb.save(update_fields=["qbd_item", "updated_at"])
    qbd._log(user, f"Material {pb.name} matched to QuickBooks item {rec.full_name} ({type_label(rec.detail)})." if rec else f"Material {pb.name} no longer matched to a QuickBooks item.")
    return pb, rec


def pick_item(user, price_book_id, text):
    """The owner types part of the QuickBooks item's name; exactly one hit is needed (same rules as matching a customer by hand)."""
    _need_owner(user)
    text = (text or "").strip()
    if len(text) < 2:
        raise ValidationError("Type part of the name QuickBooks uses for that item.")
    q = Q()
    for w in text.lower().split():
        q &= Q(full_name__icontains=w) | Q(name__icontains=w)
    hits = list(item_records().filter(q)[:60])
    exact = [r for r in hits if (r.name or "").lower() == text.lower() or (r.full_name or "").lower() == text.lower()]
    if len(exact) == 1:
        hits = exact
    if not hits:
        raise ValidationError(f'QuickBooks has no item called "{text}" that can go on a purchase order. Check the spelling, and that the Web Connector has pulled the items lately.')
    if len(hits) > 1:
        raise ValidationError("More than one fits: " + "; ".join(f"{r.full_name or r.name} ({type_label(r.detail)})" for r in hits[:6]) + (" ..." if len(hits) > 6 else "") + ". Type more of the name.")
    return set_item(user, price_book_id, hits[0].pk)


def accept_same_names(user):
    """Match every material whose QuickBooks item has exactly the same name. Returns how many."""
    _need_owner(user)
    n = 0
    for row in materials("todo"):
        if row["suggestion"] is not None and row["how"] == "Same name":
            set_item(user, row["item"].pk, row["suggestion"].pk)
            n += 1
    return n


def typed_lines(days=90, today=None):
    """Lines typed in by hand (not from the price book) on recent orders that have not been sent: [(text, how many)]. Candidates for the price book."""
    today = today or timezone.localdate()
    counts = {}
    qs = MaterialOrderLine.objects.filter(price_book_item__isnull=True, order__created_at__date__gte=today - timedelta(days=days), order__qbd_push__isnull=True)
    for text in qs.exclude(description="").values_list("description", flat=True):
        counts[text.strip()] = counts.get(text.strip(), 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))


# --- sending automatically when an order is placed (off unless an owner turns it on) -----------------------------------------------------------------
def set_auto_send(user, on):
    """Turn automatic sending on or off. Only an owner; nothing is sent by turning it on, only orders placed from then on."""
    _need_owner(user)
    lk = qbd.link()
    if lk.auto_send_orders != bool(on):
        lk.auto_send_orders = bool(on)
        lk.save(update_fields=["auto_send_orders", "updated_at"])
        qbd._log(user, f"Purchase orders are now sent to QuickBooks {'automatically when placed' if on else 'only by hand'}.")
    return lk


def set_send_units(user, on):
    """Put each line's unit in QuickBooks' U/M column when the item's unit set has it (on), or always at the end of the description (off, the default). Only an owner. Takes effect for orders sent from then on."""
    _need_owner(user)
    lk = qbd.link()
    if lk.send_units != bool(on):
        lk.send_units = bool(on)
        lk.save(update_fields=["send_units", "updated_at"])
        qbd._log(user, "Purchase order units are now sent in QuickBooks' U/M column." if on else "Purchase order units are now written at the end of each line's description.")
    return lk


def auto_queue(order_id):
    """Called after an order has been placed. Queues it for QuickBooks only when automatic sending is on and changes to QuickBooks are allowed, for an order placed today.
    It never raises and never blocks placing an order: an order that cannot go just stays on the Purchase orders page with its reason."""
    try:
        lk = QbdLink.objects.filter(pk=1).first()
        if lk is None or not lk.auto_send_orders or not qbd.writes_open(lk):
            return None
        order = MaterialOrder.objects.filter(pk=order_id).first()
        if order is None:
            return None
        return send(order, None, timezone.localdate())
    except ValidationError as e:
        log.info("Purchase order %s was not queued automatically: %s", order_id, " ".join(e.messages))
    except Exception:                                    # noqa: BLE001  placing an order must never fail because of QuickBooks
        log.warning("Automatic queueing of purchase order %s failed", order_id, exc_info=True)
    return None
