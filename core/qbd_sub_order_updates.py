"""
QuickBooks Desktop: change a subcontractor work order's purchase order that is already in QuickBooks (r338). Same two steps and the same safety rules as Material orders
(core/qbd_order_updates.py, docs/DESIGN_QBD_PURCHASE_ORDER_UPDATES.md): READ the purchase order first (kind "po_check"), decide from that fresh answer, and only then CHANGE it
(kind "po_mod") with the fresh EditSequence. A work order has one labor line, so the change is that one line: its description, quantity, rate and amount.

Topside refuses, with the reason in words and "update it in QuickBooks by hand", when the purchase order is closed, fully or partly received, has a bill or receipt linked, is for another
vendor than the subcontractor's, no longer has exactly the one line Topside sent, or that line's item or customer:job was changed there. The item on the line stays what QuickBooks has.
The subcontractor on a sent work order is never changed this way (a different subcontractor is a different purchase order). Owners only, never automatic, one update at a time.
"""
import json
import logging
from decimal import Decimal
from xml.sax.saxutils import escape

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import qbd, qbd_invoices, qbd_order_updates as ou, qbd_orders, qbd_sub_orders as so
from .models import QbdOrderUpdate, QbdPush, QbdSubOrderPush, SubWorkOrder

log = logging.getLogger(__name__)

BY_HAND = ou.BY_HAND


def latest(push):
    return push.updates.first()


def _text(desc, qty, rate_cents):
    rate = f" at ${Decimal(rate_cents) / 100:,.2f}" if rate_cents is not None else ""
    return f"{(desc or '').strip().replace(chr(10), ' / ')} - quantity {qty}{rate}"


def describe(wo, push):
    """What an update would change, for the confirmation page, in the same shape as a material order's: {'header': [], 'lines': [{state, old, new}], 'count'}."""
    info = push.line_info()
    old = info[0] if info else {}
    qty, rate, amount = so.quantity_and_rate(wo)
    old_rate = None
    rate_text = (old.get("rate") or "").strip()
    if rate_text:
        try:
            old_rate = int((Decimal(rate_text) * 100).to_integral_value())
        except Exception:                                          # noqa: BLE001 - an odd number kept from an old answer
            old_rate = None
    old_txt = _text(old.get("desc", ""), old.get("qty", ""), old_rate)
    new_txt = _text(so.description(wo), qbd_orders._qty(qty), rate)
    changed = so.fingerprint(wo) != push.fingerprint
    rows = [{"state": "changed" if changed and ou._norm(old_txt) != ou._norm(new_txt) else ("changed" if changed else "same"), "old": old_txt, "new": new_txt}]
    header = []
    if Decimal(push.amount_cents) != Decimal(so.total_cents(wo)):
        header.append({"label": "Total", "old": f"${push.amount_cents / 100:,.2f}", "new": f"${so.total_cents(wo) / 100:,.2f}"})
    return {"header": header, "lines": rows, "count": len(header) + (1 if changed else 0)}


def blocked(wo, lk=None):
    """Why this work order cannot be updated in QuickBooks right now, in words for the office; '' when it can."""
    lk = lk or qbd.link()
    try:
        push = wo.qbd_push
    except QbdSubOrderPush.DoesNotExist:
        return "This work order was never sent to QuickBooks."
    if push.outcome != QbdPush.Outcome.POSTED or not push.txn_id:
        return "It is not in QuickBooks yet."
    last = latest(push)
    if last is not None and last.outcome == QbdPush.Outcome.WAITING:
        return "An update is already on its way to QuickBooks."
    if last is not None and last.outcome == QbdPush.Outcome.UNKNOWN:
        return "The last update never got an answer from QuickBooks. Look at the purchase order in QuickBooks first."
    if push.fingerprint == so.fingerprint(wo, lk):
        return "Nothing has changed since it was sent."
    return _content_problem(wo, lk)


def _content_problem(wo, lk):
    if wo.status not in so.SENDABLE:
        return "The work order is no longer accepted (it is not updated in QuickBooks)."
    if not qbd.writes_open(lk):
        return "Changes to QuickBooks are switched off."
    if so.total_cents(wo) <= 0:
        return "The work order has no total."
    if so.matched_vendor(wo.subcontractor) is None:
        return f'The subcontractor "{wo.subcontractor.company}" is not matched to a QuickBooks vendor (QuickBooks > Match).'
    if qbd_invoices.matched_record(wo.job) is None:
        return "The job is not matched to a QuickBooks customer:job."
    return ""


def request_update(wo, user):
    """Queue the read that starts an update. Raises ValidationError with a plain reason when it must not be done."""
    qbd_orders._need_owner(user)
    lk = qbd.link()
    wo = SubWorkOrder.objects.select_related("job", "subcontractor").get(pk=wo.pk)
    why = blocked(wo, lk)
    if why:
        raise ValidationError(why)
    with transaction.atomic():
        push = QbdSubOrderPush.objects.select_for_update().get(work_order=wo)
        if push.updates.filter(outcome=QbdPush.Outcome.WAITING).exists():
            raise ValidationError("An update is already on its way to QuickBooks.")
        upd = QbdOrderUpdate.objects.create(sub_push=push, fingerprint_before=push.fingerprint, requested_by=user)
        job = qbd.enqueue_write("po_check", lambda pk: ou.check_body(push, pk), user)
        upd.check_job = job
        upd.save(update_fields=["check_job", "updated_at"])
    return upd


def evaluate(wo, push, rets):
    """The fresh answer from QuickBooks -> '' when it is safe to change, or the reason it is not."""
    if len(rets) != 1:
        return "QuickBooks could not find the purchase order (was it deleted there?)." + BY_HAND
    ret = rets[0]
    if (ret.findtext("TxnID", "") or "") != push.txn_id:
        return "QuickBooks answered with a different purchase order." + BY_HAND
    if ou._flag(ret, "IsManuallyClosed"):
        return "The purchase order is closed in QuickBooks." + BY_HAND
    if ou._flag(ret, "IsFullyReceived"):
        return "The purchase order has been fully received in QuickBooks." + BY_HAND
    if ret.findall("LinkedTxn"):
        return "A bill or receipt is linked to the purchase order in QuickBooks." + BY_HAND
    vendor = so.matched_vendor(wo.subcontractor)
    if vendor is None or (ret.findtext("VendorRef/ListID", "") or "") != vendor.list_id:
        return "The vendor on the QuickBooks purchase order is not this subcontractor." + BY_HAND
    lines = ret.findall("PurchaseOrderLineRet")
    saved = [q for q in push.line_info() if q.get("id")]
    for ln in lines:
        received = ou._dec(ln.findtext("ReceivedQuantity", ""), Decimal(0))
        if received and received > 0:
            return "Some of it has been received in QuickBooks." + BY_HAND
        if ou._flag(ln, "IsManuallyClosed"):
            return "The line is closed in QuickBooks." + BY_HAND
    if len(saved) != 1 or len(lines) != 1 or (lines[0].findtext("TxnLineID", "") or "") != saved[0]["id"]:
        return "The lines of the purchase order were changed in QuickBooks." + BY_HAND
    if (lines[0].findtext("ItemRef/ListID", "") or "") != (saved[0].get("item") or ""):
        return "The line's item was changed in QuickBooks." + BY_HAND
    customer = qbd_invoices.matched_record(wo.job)
    if customer is not None and (lines[0].findtext("CustomerRef/ListID", "") or "") != customer.list_id:
        return "The line's customer:job was changed in QuickBooks." + BY_HAND
    return ""


def build_change(wo, push, ret):
    """-> (body_for(pk), plan). The one labor line goes under its saved QuickBooks line id, on the item QuickBooks has for it."""
    customer = qbd_invoices.matched_record(wo.job)
    line = ret.findall("PurchaseOrderLineRet")[0]
    qty, rate, amount = so.quantity_and_rate(wo)
    edit = ret.findtext("EditSequence", "") or ""
    item = line.findtext("ItemRef/ListID", "") or ""
    lid = line.findtext("TxnLineID", "") or ""
    body = (f"<PurchaseOrderLineMod><TxnLineID>{escape(lid)}</TxnLineID><ItemRef><ListID>{escape(item)}</ListID></ItemRef><Desc>{escape(so.description(wo))}</Desc>"
            f"<Quantity>{qbd_orders._qty(qty)}</Quantity><Rate>{qbd_orders._money(rate)}</Rate><Amount>{qbd_orders._money(amount)}</Amount>"
            f"<CustomerRef><ListID>{escape(customer.list_id)}</ListID></CustomerRef></PurchaseOrderLineMod>")
    plan = {"fingerprint": so.fingerprint(wo), "amount": so.total_cents(wo)}

    def body_for(pk):
        return (f'<PurchaseOrderModRq requestID="{pk}"><PurchaseOrderMod><TxnID>{escape(push.txn_id)}</TxnID><EditSequence>{escape(edit)}</EditSequence>{body}'
                f"</PurchaseOrderMod></PurchaseOrderModRq>")
    return body_for, plan


def record_check(upd, rs):
    """QuickBooks answered the read for a work order's purchase order. Decide, and either stop with the reason or queue the change."""
    try:
        lk = qbd.link()
        push = upd.sub_push
        wo = SubWorkOrder.objects.select_related("job", "subcontractor").get(pk=push.work_order_id)
        rets = rs.findall("PurchaseOrderRet")
        why = _content_problem(wo, lk) or evaluate(wo, push, rets)
        if why:
            ou._refuse(upd, why)
            return
        make_body, plan = build_change(wo, push, rets[0])
        change = qbd.enqueue_write("po_mod", make_body, upd.requested_by)
    except ValidationError as e:                                   # changes were switched off in between
        ou._refuse(upd, " ".join(e.messages))
        return
    QbdOrderUpdate.objects.filter(pk=upd.pk).update(change_job=change, stage="change", fingerprint_after=plan["fingerprint"], plan=json.dumps(plan))


def record_change(upd, rs):
    """QuickBooks said yes to the modify. Refresh what Topside remembers of the purchase order, so 'changed since sent' clears."""
    ret = next((e for e in rs if e.tag == "PurchaseOrderRet"), None)
    if ret is None or not (ret.findtext("TxnID", "") or ""):
        raise qbd.QbdError("QuickBooks answered but did not say which purchase order it changed.")
    plan = ou._json(upd.plan)
    push = upd.sub_push
    push.edit_sequence = (ret.findtext("EditSequence", "") or push.edit_sequence)[:40]
    push.line_ids = json.dumps(qbd_orders.answer_lines(ret))
    push.fingerprint = plan.get("fingerprint") or push.fingerprint
    push.amount_cents = plan.get("amount", push.amount_cents)
    push.save(update_fields=["edit_sequence", "line_ids", "fingerprint", "amount_cents", "updated_at"])
    QbdOrderUpdate.objects.filter(pk=upd.pk).update(outcome=QbdPush.Outcome.POSTED, error="", finished_at=timezone.now())


def reset(upd, user=None):
    return ou.reset(upd, user)


status_line = ou.status_line
