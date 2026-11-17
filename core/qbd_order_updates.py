"""
QuickBooks Desktop: change a Material order's purchase order that is already in QuickBooks (r337). Design: docs/DESIGN_QBD_PURCHASE_ORDER_UPDATES.md.

Why it is careful. QuickBooks refuses a change built on a stale EditSequence (its accountant may have edited the PO), and a modify REPLACES the line list: a line left out is deleted.
So an update is two steps, run by the Web Connector one after the other:
  1. READ  the purchase order from QuickBooks (kind "po_check"). Nothing changes.
  2. DECIDE from that fresh answer. Topside refuses, with the reason in words and "update it in QuickBooks by hand", when the PO is closed, fully received, has any received quantity
     or linked bill/receipt, belongs to another vendor than the order's supplier, lost a line, gained a line Topside never sent, or had a line's item or customer:job changed there.
  3. CHANGE it (kind "po_mod"), using the fresh EditSequence and the full line list: each Topside line paired with its QuickBooks line id, new lines as -1, removed lines left out.
Same safety rules as every change: owner only, only while changes to QuickBooks are allowed, never automatic, one update at a time per PO, and "no answer came back" must be looked at in
QuickBooks before trying again. Changing the SUPPLIER of a sent order is never done (a different supplier is a different purchase order).
"""
import json
import logging
from decimal import ROUND_HALF_UP, Decimal
from xml.sax.saxutils import escape

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from . import qbd, qbd_invoices, qbd_orders, qbd_units
from .models import MaterialOrder, QbdOrderPush, QbdOrderUpdate, QbdPush

log = logging.getLogger(__name__)

BY_HAND = " Update it in QuickBooks by hand."


def _need_owner(user):
    if not user.has_perm("core.change_qbdlink"):
        raise PermissionDenied


def _json(text):
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _snap(push):
    return _json(push.snapshot)


def _norm(text):
    return " ".join((text or "").lower().split())


def _dec(text, default=None):
    try:
        return Decimal((text or "").strip())
    except Exception:                                              # noqa: BLE001 - a missing or odd number in an answer
        return default


def _show(text, qty):
    return f"{(text or '').strip() or 'Line'} - quantity {qty}"


# --- pairing Topside's lines with QuickBooks' lines ------------------------------------------------------------------------------------------
def pairs(order, push, lk=None):
    """[{'qb': the line QuickBooks made (dict) or None, 'new': the Topside line or None, 'old_text', 'old_qty'}] in Topside's order, then lines only QuickBooks has (removed here).
    Lines are paired by the Topside line id saved when the order was sent; an order sent before that was kept is paired by item and text."""
    lk = lk or qbd.link()
    new_lines = list(order.lines.select_related("price_book_item", "price_book_item__qbd_item").order_by("pk"))
    info = push.line_info()
    snap_lines = _snap(push).get("lines") or []
    by_pk = {ln.pk: ln for ln in new_lines}
    paired, used = {}, set()
    if snap_lines and len(snap_lines) == len(info):
        for i, q in enumerate(info):
            ln = by_pk.get(snap_lines[i].get("pk"))
            paired[i] = (q, ln, snap_lines[i].get("text", ""), snap_lines[i].get("qty", ""))
            if ln is not None:
                used.add(ln.pk)
    else:
        for i, q in enumerate(info):
            hit = None
            for ln in new_lines:
                if ln.pk in used:
                    continue
                rec = qbd_orders.item_for(ln, lk)
                texts = {_norm(qbd_orders.line_text(ln, with_unit=False)), _norm(qbd_orders.line_text(ln, with_unit=True))}
                if rec is not None and rec.list_id == q.get("item") and _norm(q.get("desc")) in texts:
                    hit = ln
                    break
            paired[i] = (q, hit, q.get("desc", ""), q.get("qty", ""))
            if hit is not None:
                used.add(hit.pk)
    out = []
    ordered = []
    for i in sorted(paired):
        q, ln, old_text, old_qty = paired[i]
        ordered.append({"qb": q, "new": ln, "old_text": old_text, "old_qty": old_qty})
    for ln in new_lines:                                           # Topside's order first; a line with no partner is new
        match = next((p for p in ordered if p["new"] is not None and p["new"].pk == ln.pk), None)
        out.append(match or {"qb": None, "new": ln, "old_text": "", "old_qty": ""})
    out += [p for p in ordered if p["new"] is None]                # lines that were taken off the order
    return out


def describe(order, push, lk=None):
    """What an update would change, for the confirmation page: {'header': [{label, old, new}], 'lines': [{state, old, new}], 'count'}."""
    lk = lk or qbd.link()
    snap = _snap(push)
    header = []
    old_date = snap.get("expected", "") if snap else None
    new_date = order.delivery_date.isoformat() if order.delivery_date else ""
    if old_date is not None and old_date != new_date:
        header.append({"label": "Delivery date", "old": old_date or "(none)", "new": new_date or "(none)"})
    rows = []
    for p in pairs(order, push, lk):
        ln, q = p["new"], p["qb"]
        new_txt = _show(qbd_orders.line_text(ln, with_unit=False), qbd_orders._qty(Decimal(ln.quantity))) if ln is not None else ""
        old_txt = _show(p["old_text"], p["old_qty"]) if q is not None else ""
        if q is None:
            rows.append({"state": "added", "old": "", "new": new_txt})
        elif ln is None:
            rows.append({"state": "removed", "old": old_txt, "new": ""})
        elif _norm(old_txt) != _norm(new_txt):
            rows.append({"state": "changed", "old": old_txt, "new": new_txt})
        else:
            rows.append({"state": "same", "old": old_txt, "new": new_txt})
    return {"header": header, "lines": rows, "count": len(header) + sum(1 for r in rows if r["state"] != "same")}


# --- whether an update can be asked for ------------------------------------------------------------------------------------------------------
def latest(push):
    return push.updates.first()


def blocked(order, lk=None):
    """Why this order cannot be updated in QuickBooks right now, in words for the office; '' when it can."""
    lk = lk or qbd.link()
    try:
        push = order.qbd_push
    except QbdOrderPush.DoesNotExist:
        return "This order was never sent to QuickBooks."
    if push.outcome != QbdPush.Outcome.POSTED or not push.txn_id:
        return "It is not in QuickBooks yet."
    last = latest(push)
    if last is not None and last.outcome == QbdPush.Outcome.WAITING:
        return "An update is already on its way to QuickBooks."
    if last is not None and last.outcome == QbdPush.Outcome.UNKNOWN:
        return "The last update never got an answer from QuickBooks. Look at the purchase order in QuickBooks first."
    if push.fingerprint == qbd_orders.fingerprint(order, lk):
        return "Nothing has changed since it was sent."
    if order.status not in qbd_orders.SENDABLE:
        return "The order is no longer placed (a cancelled order is not updated in QuickBooks)."
    if not qbd.writes_open(lk):
        return "Changes to QuickBooks are switched off."
    lines = list(order.lines.select_related("price_book_item", "price_book_item__qbd_item").order_by("pk"))
    if not lines:
        return "Nothing is left on the order."
    if any(Decimal(ln.quantity) <= 0 for ln in lines):
        return "A line has no quantity."
    if qbd_orders.matched_vendor(order.supplier) is None:
        return f'The supplier "{order.supplier.name}" is not matched to a QuickBooks vendor (QuickBooks > Match).'
    if qbd_invoices.matched_record(order.job) is None:
        return "The job is not matched to a QuickBooks customer:job."
    missing = [ln for ln in lines if qbd_orders.item_for(ln, lk) is None]
    if missing:
        return f'"{qbd_orders._name(missing[0])}" is not matched to a QuickBooks item.'
    return ""


def request_update(order, user):
    """Queue the read that starts an update. Raises ValidationError with a plain reason when it must not be done."""
    _need_owner(user)
    lk = qbd.link()
    order = MaterialOrder.objects.select_related("job", "supplier").get(pk=order.pk)
    why = blocked(order, lk)
    if why:
        raise ValidationError(why)
    with transaction.atomic():
        push = QbdOrderPush.objects.select_for_update().get(order=order)
        if push.updates.filter(outcome=QbdPush.Outcome.WAITING).exists():
            raise ValidationError("An update is already on its way to QuickBooks.")
        upd = QbdOrderUpdate.objects.create(push=push, fingerprint_before=push.fingerprint, requested_by=user)
        job = qbd.enqueue_write("po_check", lambda pk: check_body(push, pk), user)
        upd.check_job = job
        upd.save(update_fields=["check_job", "updated_at"])
    return upd


def reset(upd, user=None):
    """A person looked in QuickBooks after 'no answer came back', and the purchase order is as it was: allow trying again."""
    if upd.outcome != QbdPush.Outcome.UNKNOWN:
        raise ValidationError("Only an update that never got an answer can be reset.")
    upd.delete()


# --- step 1: read the purchase order ---------------------------------------------------------------------------------------------------------
def check_body(push, pk):
    return (f'<PurchaseOrderQueryRq requestID="{pk}"><TxnID>{escape(push.txn_id)}</TxnID><IncludeLineItems>true</IncludeLineItems>'
            f"<IncludeLinkedTxns>true</IncludeLinkedTxns></PurchaseOrderQueryRq>")


def _flag(ret, tag):
    return (ret.findtext(tag, "") or "").strip().lower() == "true"


def evaluate(order, push, rets, lk):
    """The fresh answer from QuickBooks -> '' when it is safe to change, or the reason it is not (in words)."""
    if len(rets) != 1:
        return "QuickBooks could not find the purchase order (was it deleted there?)." + BY_HAND
    ret = rets[0]
    if (ret.findtext("TxnID", "") or "") != push.txn_id:
        return "QuickBooks answered with a different purchase order." + BY_HAND
    if _flag(ret, "IsManuallyClosed"):
        return "The purchase order is closed in QuickBooks." + BY_HAND
    if _flag(ret, "IsFullyReceived"):
        return "The purchase order has been fully received in QuickBooks." + BY_HAND
    if ret.findall("LinkedTxn"):
        return "A bill or receipt is linked to the purchase order in QuickBooks." + BY_HAND
    vendor = qbd_orders.matched_vendor(order.supplier)
    if vendor is None or (ret.findtext("VendorRef/ListID", "") or "") != vendor.list_id:
        return "The vendor on the QuickBooks purchase order is not this order's supplier." + BY_HAND
    customer = qbd_invoices.matched_record(order.job)
    saved = {q.get("id"): q for q in push.line_info() if q.get("id")}
    fresh = {}
    for ln in ret.findall("PurchaseOrderLineRet"):
        lid = ln.findtext("TxnLineID", "") or ""
        fresh[lid] = ln
        received = _dec(ln.findtext("ReceivedQuantity", ""), Decimal(0))
        if received and received > 0:
            return "Some of it has been received in QuickBooks." + BY_HAND
        if _flag(ln, "IsManuallyClosed"):
            return "A line is closed in QuickBooks." + BY_HAND
    if not saved or set(fresh) - set(saved):
        return "A line was added to the purchase order in QuickBooks." + BY_HAND
    if set(saved) - set(fresh):
        return "A line was taken off the purchase order in QuickBooks." + BY_HAND
    for lid, ln in fresh.items():
        was = saved[lid]
        if (ln.findtext("ItemRef/ListID", "") or "") != (was.get("item") or ""):
            return "A line's item was changed in QuickBooks." + BY_HAND
        if customer is not None and (ln.findtext("CustomerRef/ListID", "") or "") != customer.list_id:
            return "A line's customer:job was changed in QuickBooks." + BY_HAND
    return ""


def _money(value):
    return f"{Decimal(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):f}"


def build_change(order, push, ret, lk):
    """-> (qbXML body for pk, plan dict). The line list is complete: a Topside line goes under its QuickBooks line id (-1 when it is new); a line taken off is left out."""
    customer = qbd_invoices.matched_record(order.job)
    units = qbd_units.Context() if lk.send_units else None
    fresh = {(ln.findtext("TxnLineID", "") or ""): ln for ln in ret.findall("PurchaseOrderLineRet")}
    lines_xml, plan_lines = [], []
    for p in pairs(order, push, lk):
        ln, q = p["new"], p["qb"]
        if ln is None:
            continue                                               # taken off the order: left out, so QuickBooks drops it
        item = qbd_orders.item_for(ln, lk)
        qty = Decimal(ln.quantity)
        unit = units.unit_for(item, ln.unit) if units else ""
        lid = q["id"] if q is not None else "-1"
        body = (f"<TxnLineID>{escape(lid)}</TxnLineID><ItemRef><ListID>{escape(item.list_id)}</ListID></ItemRef>"
                f"<Desc>{escape(qbd_orders.line_text(ln, with_unit=not unit))}</Desc><Quantity>{qbd_orders._qty(qty)}</Quantity>")
        if unit:
            body += f"<UnitOfMeasure>{escape(unit)}</UnitOfMeasure>"
        if ln.unit_cost_cents:
            rate = Decimal(ln.unit_cost_cents) / 100
        else:                                                      # not priced here: keep a price the accountant put on it in QuickBooks, never wipe it
            rate = _dec(fresh[lid].findtext("Rate", "")) if lid in fresh else None
        if rate is not None:
            body += f"<Rate>{_money(rate)}</Rate><Amount>{_money(qty * rate)}</Amount>"
        body += f"<CustomerRef><ListID>{escape(customer.list_id)}</ListID></CustomerRef>"
        lines_xml.append(f"<PurchaseOrderLineMod>{body}</PurchaseOrderLineMod>")
        plan_lines.append({"order_line": ln.pk, "qb_id": lid})
    expected = f"<ExpectedDate>{order.delivery_date.isoformat()}</ExpectedDate>" if order.delivery_date else ""
    edit = ret.findtext("EditSequence", "") or ""
    plan = {"snapshot": qbd_orders.snapshot(order, lk), "lines": plan_lines, "amount": qbd_orders.priced_total_cents(order), "fingerprint": qbd_orders.fingerprint(order, lk)}

    def body_for(pk):
        return (f'<PurchaseOrderModRq requestID="{pk}"><PurchaseOrderMod><TxnID>{escape(push.txn_id)}</TxnID><EditSequence>{escape(edit)}</EditSequence>'
                f"{expected}{''.join(lines_xml)}</PurchaseOrderMod></PurchaseOrderModRq>")
    return body_for, plan


def _refuse(upd, why):
    QbdOrderUpdate.objects.filter(pk=upd.pk).update(outcome=QbdPush.Outcome.REFUSED, error=why[:500], finished_at=timezone.now())


def record_check(job, rs):
    """QuickBooks answered the read. Decide, and either stop with the reason or queue the change."""
    upd = QbdOrderUpdate.objects.select_related("push", "push__order", "push__order__job", "push__order__supplier", "sub_push").filter(check_job=job).first()
    if upd is None or upd.outcome != QbdPush.Outcome.WAITING:
        return
    if upd.sub_push_id:                                            # a subcontractor work order's purchase order
        from . import qbd_sub_order_updates
        return qbd_sub_order_updates.record_check(upd, rs)
    try:
        lk = qbd.link()
        push, order = upd.push, upd.push.order
        why = blocked_after_read(order, lk) or evaluate(order, push, rs.findall("PurchaseOrderRet"), lk)
        if why:
            _refuse(upd, why)
            return
        ret = rs.findall("PurchaseOrderRet")[0]
        make_body, plan = build_change(order, push, ret, lk)
        change = qbd.enqueue_write("po_mod", make_body, upd.requested_by)
    except ValidationError as e:                                   # changes were switched off in between
        _refuse(upd, " ".join(e.messages))
        return
    QbdOrderUpdate.objects.filter(pk=upd.pk).update(change_job=change, stage="change", fingerprint_after=plan["fingerprint"], plan=json.dumps(plan))


def blocked_after_read(order, lk):
    """The same content checks as asking for an update, run again now (the order may have changed while the read waited), minus 'already waiting'."""
    fresh = MaterialOrder.objects.select_related("job", "supplier").get(pk=order.pk)
    if fresh.status not in qbd_orders.SENDABLE:
        return "The order is no longer placed." + BY_HAND
    lines = list(fresh.lines.select_related("price_book_item", "price_book_item__qbd_item").order_by("pk"))
    if not lines or any(Decimal(ln.quantity) <= 0 for ln in lines):
        return "The order has no lines, or a line with no quantity."
    if qbd_orders.matched_vendor(fresh.supplier) is None or qbd_invoices.matched_record(fresh.job) is None:
        return "The supplier or the job is no longer matched to QuickBooks."
    if any(qbd_orders.item_for(ln, lk) is None for ln in lines):
        return "A line is not matched to a QuickBooks item."
    return ""


# --- step 3: the change was made -------------------------------------------------------------------------------------------------------------
def record_change(job, rs):
    """QuickBooks said yes to the modify. Refresh what Topside remembers of the purchase order, so 'changed since sent' clears."""
    upd = QbdOrderUpdate.objects.select_related("push", "sub_push").filter(change_job=job).first()
    if upd is None:
        return
    if upd.sub_push_id:
        from . import qbd_sub_order_updates
        return qbd_sub_order_updates.record_change(upd, rs)
    ret = next((e for e in rs if e.tag == "PurchaseOrderRet"), None)
    if ret is None or not (ret.findtext("TxnID", "") or ""):
        raise qbd.QbdError("QuickBooks answered but did not say which purchase order it changed.")
    plan = _json(upd.plan)
    push = upd.push
    push.edit_sequence = (ret.findtext("EditSequence", "") or push.edit_sequence)[:40]
    push.line_ids = json.dumps(qbd_orders.answer_lines(ret))
    push.fingerprint = plan.get("fingerprint") or push.fingerprint
    push.snapshot = json.dumps(plan.get("snapshot") or {})
    push.amount_cents = plan.get("amount", push.amount_cents)
    push.save(update_fields=["edit_sequence", "line_ids", "fingerprint", "snapshot", "amount_cents", "updated_at"])
    QbdOrderUpdate.objects.filter(pk=upd.pk).update(outcome=QbdPush.Outcome.POSTED, error="", finished_at=timezone.now())


def record_failure(job, message, was_sent):
    """A job of an update failed. The read failing changes nothing, so it is always safe to try again. The change itself is 'refused' only when we are certain nothing was changed."""
    QbdOrderUpdate.objects.filter(check_job=job, outcome=QbdPush.Outcome.WAITING).update(
        outcome=QbdPush.Outcome.REFUSED, error=(message + " Nothing was changed.")[:500], finished_at=timezone.now())
    certain = (not was_sent) or message.startswith("QuickBooks said")
    QbdOrderUpdate.objects.filter(change_job=job).exclude(outcome=QbdPush.Outcome.POSTED).update(
        outcome=QbdPush.Outcome.REFUSED if certain else QbdPush.Outcome.UNKNOWN, error=message[:500], finished_at=timezone.now())


def status_line(upd):
    """One line about an update attempt for the Purchase orders page."""
    if upd is None:
        return ""
    if upd.outcome == QbdPush.Outcome.WAITING:
        return "Update on its way to QuickBooks."
    if upd.outcome == QbdPush.Outcome.POSTED:
        return f"Updated in QuickBooks {timezone.localtime(upd.finished_at):%b} {timezone.localtime(upd.finished_at).day}." if upd.finished_at else "Updated in QuickBooks."
    if upd.outcome == QbdPush.Outcome.REFUSED:
        return f"Not updated: {upd.error}"
    return "The update never got an answer from QuickBooks. Look at the purchase order in QuickBooks before trying again."
