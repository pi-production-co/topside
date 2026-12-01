"""
QuickBooks Desktop: the saved start date, "entered by hand", and what is still waiting to go (r371; design in docs/DESIGN_QBD_START_DATE.md).

* The **start date** (QbdLink.start_on, QuickBooks > Settings) is the day Topside starts putting things into QuickBooks. Everything on or after it stays listed on its
  page until it is in QuickBooks, on its way, or marked "entered by hand"; older history is left to the books. Until it is set, the pages look back 14 days
  (30 for Stripe payouts), as they always did.
* **Entered by hand**: an owner says an item is already in QuickBooks because someone typed it in. It gets the push outcome "manual", is never sent, and stops
  counting as waiting. An owner can undo it. Both are written to Setup > Activity.
* **Waiting** is worked out from the database alone (no reasons needed), so the dashboard can count it cheaply: things that happened since the start date, that
  belong in QuickBooks (sent invoices, payments, payouts, placed orders, accepted work orders; nothing that came from QuickBooks), and that are not in QuickBooks,
  on their way or entered by hand. That includes ones that cannot go yet for a reason a person must fix, which is the point: they must not wait unseen.

Pure rules, no HTML. The pages are core/qbd_views.py; the dashboard alert is core/attention.py.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from . import qbd
from .models import Invoice, MaterialOrder, Payment, QbdOrderPush, QbdPaymentPush, QbdPush, QbdSubOrderPush, StripePayout, SubWorkOrder

FALLBACK_DAYS = 14              # no start date yet: how far back the pages look, as before r371
ALERT_DAYS = 3                  # the dashboard mentions something once it has waited this long
BY_HAND = QbdPush.Outcome.MANUAL
BY_HAND_REASON = "Entered by hand in QuickBooks."
SETTLED = (QbdPush.Outcome.POSTED, QbdPush.Outcome.WAITING, QbdPush.Outcome.MANUAL)


# --- the start date ------------------------------------------------------------------------------------------------------------------------------------
def start_on(lk=None):
    return (lk or qbd.link()).start_on


def default_since(lk=None, fallback_days=FALLBACK_DAYS):
    return start_on(lk) or timezone.localdate() - timedelta(days=fallback_days)


def page_since(raw, lk=None, fallback_days=FALLBACK_DAYS):
    """The date a page shows from: the one typed in its date box, else the saved start date, else the old rolling window."""
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return default_since(lk, fallback_days)


def page_note(since, lk=None):
    """What the date line on each page should say: {'start', 'unset', 'before_start'}."""
    s = start_on(lk)
    return {"start": s, "unset": s is None, "before_start": bool(s and since < s)}


def suggested_start():
    """A starting point for the settings page: the day of the first thing Topside put into QuickBooks (None when nothing has gone yet)."""
    days = []
    for model in (QbdPush, QbdPaymentPush, QbdOrderPush, QbdSubOrderPush, StripePayout):
        first = model.objects.filter(outcome=QbdPush.Outcome.POSTED, posted_at__isnull=False).order_by("posted_at").values_list("posted_at", flat=True).first()
        if first:
            days.append(timezone.localdate(first))
    return min(days) if days else None


def save_start(user, raw):
    """Owners only. raw: 'YYYY-MM-DD' or '' to clear. Returns True when it changed."""
    if not user.has_perm("core.change_qbdlink"):
        raise PermissionDenied
    raw = (raw or "").strip()
    try:
        new = date.fromisoformat(raw) if raw else None
    except ValueError:
        raise ValidationError("The start date is not a date.")
    if new and new > timezone.localdate():
        raise ValidationError("The start date cannot be in the future.")
    lk = qbd.link()
    if lk.start_on == new:
        return False
    old = lk.start_on
    lk.start_on = new
    lk.save(update_fields=["start_on", "updated_at"])
    qbd._log(user, f"QuickBooks start date: {_day(old) or 'none'} -> {_day(new) or 'none'}")
    return True


def _day(d):
    return f"{d:%b} {d.day}, {d.year}" if d else ""


# --- the five kinds ------------------------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Kind:
    key: str
    one: str                     # "invoice"
    many: str                    # "invoices"
    page: str                    # url name of its QuickBooks page
    fallback_days: int
    due: Callable                # since -> queryset of records that belong in QuickBooks, happened since then, and are not settled
    day_of: Callable             # record -> the date compared with the start date
    label: Callable              # record -> short text for a list ("Invoice 1042", "PO 3301")
    push_of: Callable            # record -> its push row or None (a payout is its own row)
    blocked: Callable            # (record, since, lk) -> reason or ''


def _push(rec, attr, model):
    try:
        return getattr(rec, attr)
    except model.DoesNotExist:
        return None


def _invoice_due(since):
    return (Invoice.objects.filter(status=Invoice.Status.SENT, source_ref="", qbo_id="").filter(Q(sent_at__date__gte=since) | Q(sent_at__isnull=True, created_at__date__gte=since))
            .exclude(qbd_push__outcome__in=SETTLED).select_related("job", "job__primary_contact").order_by("-pk"))


def _payment_due(since):
    from .qbd_payments import IMPORTED_REF
    return (Payment.objects.exclude(provider="quickbooks").exclude(reference=IMPORTED_REF).filter(received_at__gte=since).exclude(qbd_push__outcome__in=SETTLED)
            .select_related("invoice", "invoice__job", "invoice__job__primary_contact").order_by("-pk"))


def _payout_due(since):
    return StripePayout.objects.filter(arrived_on__gte=since).exclude(outcome__in=SETTLED).order_by("-arrived_on", "-pk")


def _order_due(since):
    from .qbd_orders import SENDABLE
    return (MaterialOrder.objects.filter(status__in=SENDABLE, source_ref="").filter(Q(placed_at__date__gte=since) | Q(placed_at__isnull=True, created_at__date__gte=since))
            .exclude(qbd_push__outcome__in=SETTLED).select_related("job", "job__primary_contact", "supplier").order_by("-pk"))


def _sub_due(since):
    from .qbd_sub_orders import SENDABLE
    return (SubWorkOrder.objects.filter(status__in=SENDABLE, created_at__date__gte=since).exclude(qbd_push__outcome__in=SETTLED)
            .select_related("job", "subcontractor").order_by("-pk"))


def _blocked(module, name="blocked"):
    def run(rec, since, lk):
        import importlib
        return getattr(importlib.import_module(f"core.{module}"), name)(rec, since, lk)
    return run


def _invoice_label(inv):
    return f"Invoice {qbd.invoices_number(inv)}"


KINDS = {
    "invoice": Kind("invoice", "invoice", "invoices", "qbd_invoices", FALLBACK_DAYS, _invoice_due,
                    lambda r: timezone.localdate(r.sent_at or r.created_at), _invoice_label, lambda r: _push(r, "qbd_push", QbdPush), _blocked("qbd_invoices")),
    "payment": Kind("payment", "payment", "payments", "qbd_payments", FALLBACK_DAYS, _payment_due,
                    lambda r: r.received_at, lambda r: f"Payment on invoice {qbd.invoices_number(r.invoice)}", lambda r: _push(r, "qbd_push", QbdPaymentPush), _blocked("qbd_payments")),
    "payout": Kind("payout", "Stripe payout", "Stripe payouts", "qbd_payouts", 30, _payout_due,
                   lambda r: r.arrived_on, lambda r: f"Stripe payout {r.po_id}", lambda r: r, _blocked("qbd_payouts")),
    "order": Kind("order", "material order", "material orders", "qbd_orders", FALLBACK_DAYS, _order_due,
                  lambda r: timezone.localdate(r.placed_at or r.created_at), lambda r: f"PO {r.po_number}" if r.po_number else f"Material order {r.pk}",
                  lambda r: _push(r, "qbd_push", QbdOrderPush), _blocked("qbd_orders")),
    "sub": Kind("sub", "subcontractor work order", "subcontractor work orders", "qbd_orders", FALLBACK_DAYS, _sub_due,
                lambda r: timezone.localdate(r.created_at), lambda r: f"PO {r.po_number}" if r.po_number else f"Work order {r.pk}",
                lambda r: _push(r, "qbd_push", QbdSubOrderPush), _blocked("qbd_sub_orders")),
}
PUSH_MODELS = {"invoice": (QbdPush, "invoice"), "payment": (QbdPaymentPush, "payment"), "order": (QbdOrderPush, "order"), "sub": (QbdSubOrderPush, "work_order")}
RECORD_MODELS = {"invoice": Invoice, "payment": Payment, "payout": StripePayout, "order": MaterialOrder, "sub": SubWorkOrder}


def kind(key):
    if key not in KINDS:
        raise ValidationError("Unknown kind.")
    return KINDS[key]


# --- what is waiting -----------------------------------------------------------------------------------------------------------------------------------
def waiting_rows(key, since, lk=None, limit=200):
    """For a page: everything due since `since` that is not in QuickBooks yet, each with its reason ('Ready to send.' when it can go). -> (rows, total)."""
    lk = lk or qbd.link()
    k = kind(key)
    qs = k.due(since)
    total = qs.count()
    rows = []
    for rec in qs[:limit]:
        why = k.blocked(rec, since, lk)
        rows.append({"kind": key, "id": rec.pk, "label": k.label(rec), "day": k.day_of(rec), "why": why or "Ready to send.", "ready": not why})
    return rows, total


def by_hand_rows(key, limit=30):
    """Recently marked 'entered by hand', newest first, for the undo list."""
    if key == "payout":
        recs = StripePayout.objects.filter(outcome=BY_HAND).select_related("requested_by").order_by("-updated_at")[:limit]
        return [{"kind": key, "id": r.pk, "label": kind(key).label(r), "who": _name(r.requested_by), "when": r.updated_at} for r in recs]
    model, fk = PUSH_MODELS[key]
    pushes = model.objects.filter(outcome=BY_HAND).select_related(fk, "requested_by").order_by("-updated_at")[:limit]
    return [{"kind": key, "id": getattr(p, fk + "_id"), "label": kind(key).label(getattr(p, fk)), "who": _name(p.requested_by), "when": p.updated_at} for p in pushes]


def _name(user):
    return (user.get_full_name() or user.get_username()) if user else ""


def alert_counts(lk=None, now=None):
    """{key: number waiting more than ALERT_DAYS days} for the dashboard, counting from the start date (or the old window while it is unset)."""
    lk = lk or qbd.link()
    today = timezone.localdate(now) if now else timezone.localdate()
    cutoff = today - timedelta(days=ALERT_DAYS)
    out = {}
    for key, k in KINDS.items():
        qs = k.due(default_since(lk, k.fallback_days))
        n = sum(1 for rec in qs if k.day_of(rec) <= cutoff)
        if n:
            out[key] = n
    return out


def alert(lk=None, now=None):
    """(count, url of the page with the most, ['2 payments', '1 invoice']) or (0, '', []). Only while changes to QuickBooks are allowed."""
    from . import accounting_switch
    if not accounting_switch.quickbooks_on():                  # the QuickBooks pages are switched off for this copy (CRM_QUICKBOOKS)
        return 0, "", []
    lk = lk or qbd.link()
    if not qbd.writes_open(lk):
        return 0, "", []
    counts = alert_counts(lk, now)
    if not counts:
        return 0, "", []
    top = max(counts, key=lambda key: counts[key])
    parts = [f"{n} {kind(key).one if n == 1 else kind(key).many}" for key, n in sorted(counts.items(), key=lambda kv: -kv[1])]
    return sum(counts.values()), reverse(kind(top).page), parts


# --- entered by hand -----------------------------------------------------------------------------------------------------------------------------------
def mark_by_hand(key, record_id, user, checked=False):
    """An owner says this is already in QuickBooks, typed in by hand. It is never sent afterwards. Returns the record's label."""
    if not user.has_perm("core.change_qbdlink"):
        raise PermissionDenied
    if not checked:
        raise ValidationError("Tick the box to say you looked in QuickBooks and it is there.")
    k = kind(key)
    with transaction.atomic():
        rec = RECORD_MODELS[key].objects.select_for_update().filter(pk=record_id).first()
        if rec is None:
            raise ValidationError("That one is gone.")
        if key == "payout":
            push = rec
        else:
            model, fk = PUSH_MODELS[key]
            push = model.objects.select_for_update().filter(**{fk: rec}).first()
        if push is not None and push.outcome in SETTLED:
            raise ValidationError({QbdPush.Outcome.POSTED: "It is already in QuickBooks.", QbdPush.Outcome.WAITING: "It is on its way to QuickBooks; wait for the answer.",
                                   BY_HAND: "It is already marked as entered by hand."}[push.outcome])
        if push is None:
            model, fk = PUSH_MODELS[key]
            push = model(**{fk: rec})
        push.outcome, push.job, push.error, push.requested_by = BY_HAND, None, "", user
        push.save()
    label = k.label(rec)
    qbd._log(user, f"{label}: marked as entered by hand in QuickBooks (it will not be sent).")
    return label


def undo_by_hand(key, record_id, user):
    """Back to waiting. Only for one marked 'entered by hand'. Returns the record's label."""
    if not user.has_perm("core.change_qbdlink"):
        raise PermissionDenied
    k = kind(key)
    with transaction.atomic():
        rec = RECORD_MODELS[key].objects.select_for_update().filter(pk=record_id).first()
        if rec is None:
            raise ValidationError("That one is gone.")
        if key == "payout":
            if rec.outcome != BY_HAND:
                raise ValidationError("Only one marked as entered by hand can be put back.")
            rec.outcome, rec.requested_by = "", None
            rec.save(update_fields=["outcome", "requested_by", "updated_at"])
        else:
            model, fk = PUSH_MODELS[key]
            push = model.objects.select_for_update().filter(**{fk: rec}).first()
            if push is None or push.outcome != BY_HAND:
                raise ValidationError("Only one marked as entered by hand can be put back.")
            push.delete()
    label = k.label(rec)
    qbd._log(user, f"{label}: no longer marked as entered by hand; it is waiting to go to QuickBooks again.")
    return label
