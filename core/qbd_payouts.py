"""
QuickBooks Desktop: record each Stripe payout as ONE bank deposit (r310).

Customers pay by card or bank transfer on Stripe's page; Topside records each payment (r307 sends it to QuickBooks into Undeposited Funds). Stripe later pays the
money to the bank in a lump, less its own fee. This module reads each payout from Stripe, checks it against Topside's payments, and sends one deposit that
moves those payments out of Undeposited Funds into the bank and takes Stripe's fee out as an expense, so the deposit equals what the bank statement shows.

Rules:
  * Only through qbd.enqueue_write (nothing happens unless an owner switched "Allow changes to QuickBooks" on).
  * Every payment in the payout must be a Topside payment already in QuickBooks (r307), for exactly the amount Stripe took, and not in another deposit.
    Anything else in the payout (a refund, a dispute, an adjustment) holds the whole payout for a person: nothing is guessed.
  * The deposit total must equal the payout amount Stripe reports.
  * One StripePayout row per Stripe payout id; same outcomes and "never send twice" rule as invoices.
"""
import urllib.parse
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
from xml.sax.saxutils import escape

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import qbd, stripe_pay
from .models import Payment, QbdPaymentPush, QbdPush, StripePayout

MAX_PER_SEND = 10
PAYMENT_TYPES = ("charge", "payment")


def _get(path, **params):
    return stripe_pay._api("GET", path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else ""))


def _payout_lines(po_id):
    out, after = [], None
    for _ in range(50):
        params = {"payout": po_id, "limit": 100, "expand[]": "data.source"}
        if after:
            params["starting_after"] = after
        page = _get("/balance_transactions", **params)
        for t in page.get("data", []):
            src = t.get("source") if isinstance(t.get("source"), dict) else {}
            out.append({"id": t.get("id", ""), "type": t.get("type", ""), "gross": int(t.get("amount", 0)), "fee": int(t.get("fee", 0)), "net": int(t.get("net", 0)),
                        "pi": (src.get("payment_intent") or "") if isinstance(src.get("payment_intent", ""), str) else ""})
        if not page.get("has_more") or not page.get("data"):
            break
        after = page["data"][-1]["id"]
    return out


def refresh(since):
    """Ask Stripe for paid payouts that arrived on or after `since` and keep a copy. Returns (new, updated). Raises stripe_pay.StripeError in plain words."""
    stamp = int(datetime(since.year, since.month, since.day, tzinfo=dt_timezone.utc).timestamp())
    made = changed = 0
    page = _get("/payouts", limit=50, status="paid", **{"arrival_date[gte]": stamp})
    for po in page.get("data", []):
        po_id = po.get("id", "")
        if not po_id or po.get("type", "bank_account") not in ("bank_account", "card"):
            continue
        arrived = datetime.fromtimestamp(int(po.get("arrival_date") or po.get("created") or 0), tz=dt_timezone.utc).date()
        existing = StripePayout.objects.filter(po_id=po_id).first()
        if existing and existing.outcome in (QbdPush.Outcome.POSTED, QbdPush.Outcome.WAITING, QbdPush.Outcome.UNKNOWN):
            continue                                                       # already handled: Stripe's copy is not allowed to change it
        lines = _payout_lines(po_id)
        if existing:
            existing.arrived_on, existing.amount_cents, existing.lines = arrived, int(po.get("amount", 0)), lines
            existing.save(update_fields=["arrived_on", "amount_cents", "lines", "updated_at"])
            changed += 1
        else:
            StripePayout.objects.create(po_id=po_id, arrived_on=arrived, amount_cents=int(po.get("amount", 0)), lines=lines)
            made += 1
    return made, changed


def _in_another_deposit(pi, this):
    for other in StripePayout.objects.exclude(pk=this.pk).filter(outcome__in=(QbdPush.Outcome.POSTED, QbdPush.Outcome.WAITING, QbdPush.Outcome.UNKNOWN)):
        if any(ln.get("pi") == pi for ln in other.lines):
            return True
    return False


def analyse(payout):
    """-> (payments [(Payment, push)], fee_cents, why). `why` is '' when the payout is ready to send."""
    pays, fee = [], 0
    if not payout.lines:
        return [], 0, "Stripe listed nothing inside this payout."
    for ln in payout.lines:
        if ln["type"] not in PAYMENT_TYPES:
            return [], 0, f"Contains a \"{ln['type']}\" item (a refund, dispute or adjustment). A person has to book this payout."
        pay = Payment.objects.filter(provider="stripe", provider_ref=ln["pi"]).select_related("invoice").first() if ln["pi"] else None
        if pay is None:
            return [], 0, "Contains a payment Topside has no record of."
        if pay.amount_cents + pay.fee_cents != ln["gross"]:
            return [], 0, f"Topside recorded ${pay.amount_cents / 100:,.2f} but Stripe took ${ln['gross'] / 100:,.2f}."
        try:
            push = pay.qbd_push
        except QbdPaymentPush.DoesNotExist:
            push = None
        if push is not None and push.outcome == QbdPush.Outcome.MANUAL:      # r371: QuickBooks has it, but Topside has no id to put in the deposit
            return [], 0, (f"The payment on invoice {qbd.invoices_number(pay.invoice)} was entered by hand in QuickBooks, so Topside cannot build this deposit. "
                           "Enter the deposit by hand too, then mark it as entered by hand.")
        if push is None or push.outcome != QbdPush.Outcome.POSTED or not push.txn_id:
            return [], 0, f"The payment on invoice {pay.invoice_id} is not in QuickBooks yet. Send it first."
        if _in_another_deposit(ln["pi"], payout):
            return [], 0, "One of its payments is already in another deposit."
        pays.append((pay, push))
        fee += ln["fee"]
    if sum(ln["net"] for ln in payout.lines) != payout.amount_cents:
        return [], 0, "Stripe's own totals do not add up to the payout amount."
    return pays, fee, ""


def blocked(payout, since=None, lk=None):
    lk = lk or qbd.link()
    if payout.outcome == QbdPush.Outcome.POSTED:
        return "Already in QuickBooks."
    if payout.outcome == QbdPush.Outcome.WAITING:
        return "On its way to QuickBooks."
    if payout.outcome == QbdPush.Outcome.UNKNOWN:
        return "QuickBooks never confirmed this one. Look for it in QuickBooks first."
    if payout.outcome == QbdPush.Outcome.MANUAL:
        return "Entered by hand in QuickBooks."
    if since and payout.arrived_on < since:
        return "Arrived before the start date."
    if lk.bank_account_id is None:
        return "No bank account chosen on the QuickBooks settings page."
    if lk.fee_account_id is None:
        return "No Stripe fees account chosen on the QuickBooks settings page."
    return analyse(payout)[2]


def _money(cents):
    return f"{Decimal(cents) / 100:.2f}"


def body_for(payout, pk, lk):
    """The qbXML request. Element order is the order QuickBooks requires."""
    pays, fee, why = analyse(payout)
    if why:
        raise ValidationError(why)
    lines = "".join(f"<DepositLineAdd><PaymentTxnID>{escape(push.txn_id)}</PaymentTxnID></DepositLineAdd>" for _p, push in pays)
    if fee:
        lines += (f"<DepositLineAdd><AccountRef><ListID>{escape(lk.fee_account.list_id)}</ListID></AccountRef><Memo>Stripe processing fees</Memo>"
                  f"<Amount>-{_money(fee)}</Amount></DepositLineAdd>")
    return (f'<DepositAddRq requestID="{pk}"><DepositAdd><TxnDate>{payout.arrived_on.isoformat()}</TxnDate><DepositToAccountRef><ListID>{escape(lk.bank_account.list_id)}</ListID></DepositToAccountRef>'
            f"<Memo>{escape('Made by Topside: Stripe payout ' + payout.po_id)}</Memo>{lines}</DepositAdd></DepositAddRq>")


def send(payout, user=None, since=None):
    lk = qbd.link()
    payout = StripePayout.objects.get(pk=payout.pk)
    why = blocked(payout, since, lk)
    if why:
        raise ValidationError(why)
    with transaction.atomic():
        payout = StripePayout.objects.select_for_update().get(pk=payout.pk)
        if payout.outcome == QbdPush.Outcome.POSTED:
            raise ValidationError("Already in QuickBooks.")
        job = qbd.enqueue_write("deposit_add", lambda pk: body_for(payout, pk, lk), user)
        payout.job, payout.outcome, payout.error, payout.requested_by = job, QbdPush.Outcome.WAITING, "", user
        payout.save()
    return payout


def reset(payout, user=None):
    if payout.outcome not in (QbdPush.Outcome.UNKNOWN, QbdPush.Outcome.REFUSED):
        raise ValidationError("Only a send that did not happen can be reset.")
    payout.outcome, payout.job, payout.error = "", None, ""
    payout.save(update_fields=["outcome", "job", "error", "updated_at"])


def record_answer(job, rs):
    ret = next((e for e in rs if e.tag == "DepositRet"), None)
    txn = ret.findtext("TxnID", "") if ret is not None else ""
    if not txn:
        raise qbd.QbdError("QuickBooks answered but did not say which deposit it made.")
    StripePayout.objects.filter(job=job).update(outcome=QbdPush.Outcome.POSTED, txn_id=txn[:40], posted_at=timezone.now(), error="")


def record_failure(job, message, was_sent):
    certain = (not was_sent) or message.startswith("QuickBooks said")
    StripePayout.objects.filter(job=job).exclude(outcome=QbdPush.Outcome.POSTED).update(
        outcome=QbdPush.Outcome.REFUSED if certain else QbdPush.Outcome.UNKNOWN, error=message[:500])
