"""
Online payments with Stripe (Phase C, piece 1): the customer pays an invoice by card or by bank transfer (ACH) on Stripe's own page.

How it works
  - The keys live on the web host, never in the database: STRIPE_SECRET_KEY (sk_test_... or sk_live_...) and STRIPE_WEBHOOK_SECRET (whsec_...).
    Test keys mean nobody is really charged. Nothing here handles card or bank numbers: the customer types them on Stripe.
  - The customer's invoice page has "Pay by card" and "Pay by bank". Each makes a Stripe Checkout session for the invoice's balance and sends the
    customer there. A card payment may carry the card fee (the Card fee percent in Branding, only when switched on here), shown on Stripe's page
    as its own line; a bank transfer never does. The fee is kept on the payment, not the invoice, same as phone payments (core/card_fee.py).
  - The payment is recorded ONLY when Stripe tells us it succeeded (a signed webhook), never because the customer's browser came back. Each Stripe
    payment is saved once, keyed by its payment id (Payment.provider_ref), so a repeated message can never count it twice. It goes into the books
    through the same path as any other payment.
  - Bank transfers take a few days to clear: Stripe says "paid" later, and the payment is recorded then.
Calls to Stripe go through _api(), so tests never touch the network. Pure data layer (no HTML).
"""
import hashlib
import hmac
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from . import card_fee, changelog, estimate_share
from .models import Invoice, Payment, StripeSettings

log = logging.getLogger(__name__)

API = "https://api.stripe.com/v1"
PROVIDER = "stripe"
TOLERANCE = 300                      # seconds a webhook's timestamp may differ from ours


class StripeError(Exception):
    """Something to tell the person in plain words."""


def secret_key():
    return os.environ.get("STRIPE_SECRET_KEY", "").strip()


def webhook_secret():
    return os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()


def mode():
    k = secret_key()
    if not k:
        return ""
    return "live" if k.startswith(("sk_live_", "rk_live_")) else "test"


def ready():
    """Paying with Stripe is switched on and the keys are there."""
    s = StripeSettings.current()
    return bool(s.enabled and secret_key() and webhook_secret() and (s.allow_card or s.allow_ach))


def _api(method, path, data=None):
    """One call to Stripe. Returns the JSON. Raises StripeError (the message never contains a key)."""
    key = secret_key()
    if not key:
        raise StripeError("Stripe is not set up yet: STRIPE_SECRET_KEY is missing on the server.")
    body = urllib.parse.urlencode(_flat(data or {})).encode() if data else None
    req = urllib.request.Request(API + path, data=body, method=method, headers={"Authorization": f"Bearer {key}", "Stripe-Version": "2024-06-20"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            msg = json.loads(exc.read().decode()).get("error", {}).get("message", "")
        except Exception:                                    # noqa: BLE001
            msg = ""
        log.warning("Stripe refused a call: %s %s", exc.code, msg)
        raise StripeError(msg or f"Stripe refused the request ({exc.code}).")
    except Exception as exc:                                 # noqa: BLE001
        log.warning("Stripe call failed: %s", type(exc).__name__)
        raise StripeError("Could not reach Stripe. Try again in a moment.")


def _flat(d, prefix=""):
    """{'a': {'b': 1}, 'c': [{'d': 2}]} -> [('a[b]', 1), ('c[0][d]', 2)] (Stripe's form encoding)."""
    out = []
    for k, v in d.items():
        name = f"{prefix}[{k}]" if prefix else str(k)
        if isinstance(v, dict):
            out += _flat(v, name)
        elif isinstance(v, (list, tuple)):
            for i, item in enumerate(v):
                out += _flat(item, f"{name}[{i}]") if isinstance(item, dict) else [(f"{name}[{i}]", item)]
        else:
            out.append((name, v))
    return out


def test_connection():
    """('ok', 'Account name (test mode)') or raises StripeError. Reads the account's name only."""
    acct = _api("GET", "/account")
    name = (acct.get("settings", {}).get("dashboard", {}).get("display_name") or acct.get("business_profile", {}).get("name") or acct.get("id") or "your account")
    return f"{name} ({mode()} mode)"


def card_fee_for(balance_cents):
    s = StripeSettings.current()
    return card_fee.fee_for(balance_cents, card_fee.pct()) if s.pass_card_fee else 0


def options(invoice):
    """What the customer's page may offer: [{'method': 'card'|'ach', 'label', 'amount_cents', 'fee_cents'}]. Empty when not payable."""
    if not ready() or invoice.status != Invoice.Status.SENT:
        return []
    bal = invoice.balance_cents
    if bal <= 0:
        return []
    s = StripeSettings.current()
    out = []
    if s.allow_card:
        fee = card_fee_for(bal)
        out.append({"method": "card", "label": "Pay by card", "amount_cents": bal, "fee_cents": fee, "total_cents": bal + fee,
                    "total_dollars": f"{(bal + fee) / 100:,.2f}", "fee_dollars": f"{fee / 100:,.2f}"})
    if s.allow_ach:
        out.append({"method": "ach", "label": "Pay by bank transfer", "amount_cents": bal, "fee_cents": 0, "total_cents": bal,
                    "total_dollars": f"{bal / 100:,.2f}", "fee_dollars": "0.00"})
    return out


def create_checkout(invoice, method, return_url):
    """A Stripe Checkout session for the invoice's whole balance. Returns its address. Raises StripeError."""
    opt = next((o for o in options(invoice) if o["method"] == method), None)
    if opt is None:
        raise StripeError("That way of paying is not available for this invoice.")
    from . import invoices
    number = invoices.number(invoice)
    lines = [{"quantity": 1, "price_data": {"currency": "usd", "unit_amount": opt["amount_cents"], "product_data": {"name": f"Invoice {number}"}}}]
    if opt["fee_cents"]:
        lines.append({"quantity": 1, "price_data": {"currency": "usd", "unit_amount": opt["fee_cents"], "product_data": {"name": f"Card fee ({card_fee.pct_text(card_fee.pct())})"}}})
    meta = {"invoice_id": str(invoice.pk), "method": method, "amount_cents": str(opt["amount_cents"]), "fee_cents": str(opt["fee_cents"])}
    data = {"mode": "payment", "line_items": lines, "payment_method_types": ["card" if method == "card" else "us_bank_account"],
            "client_reference_id": str(invoice.pk), "metadata": meta, "payment_intent_data": {"metadata": meta},
            "success_url": return_url + "?paid=1", "cancel_url": return_url}
    email = (invoice.job.primary_contact.email or "").strip()
    if email:
        data["customer_email"] = email
    session = _api("POST", "/checkout/sessions", data)
    url = session.get("url") or ""
    if not url.startswith("https://"):
        raise StripeError("Stripe did not give a payment page. Try again.")
    return url


# --------------------------------------------------------------------------
# Webhook
# --------------------------------------------------------------------------
class BadSignature(Exception):
    pass


def verify(payload, header, now=None):
    """The event (a dict) when the signature is genuine and fresh; otherwise BadSignature. `payload` is the raw body bytes."""
    secret = webhook_secret()
    if not secret or not header:
        raise BadSignature("missing")
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    stamp = parts.get("t", "")
    sigs = [v for k, v in (p.split("=", 1) for p in header.split(",") if "=" in p) if k == "v1"]
    try:
        t = int(stamp)
    except ValueError:
        raise BadSignature("timestamp")
    if abs((now or time.time()) - t) > TOLERANCE:
        raise BadSignature("too old")
    expected = hmac.new(secret.encode(), f"{stamp}.".encode() + payload, hashlib.sha256).hexdigest()
    try:
        good = any(hmac.compare_digest(expected, s) for s in sigs)
    except TypeError:                                        # a header with non-ASCII characters: not a real signature
        good = False
    if not good:
        raise BadSignature("signature")
    try:
        return json.loads(payload.decode())
    except ValueError:
        raise BadSignature("body")


def handle(event):
    """Act on one verified event. Returns a short text for the log. Raises on a real problem so Stripe tries again."""
    kind = event.get("type", "")
    obj = (event.get("data") or {}).get("object") or {}
    if kind in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        if obj.get("payment_status") != "paid":
            return "waiting for the bank"                          # a bank transfer: Stripe will say paid later
        return record_payment(obj)
    if kind == "checkout.session.async_payment_failed":
        return note_failed(obj)
    return "ignored"


def _ints(meta):
    try:
        return int(meta.get("amount_cents")), int(meta.get("fee_cents") or 0)
    except (TypeError, ValueError):
        return None, None


def record_payment(session):
    meta = session.get("metadata") or {}
    ref = session.get("payment_intent") or session.get("id") or ""
    amount, fee = _ints(meta)
    if not ref or amount is None or not str(meta.get("invoice_id", "")).isdigit():
        log.warning("Stripe payment without our details: %s", session.get("id"))
        return "not ours"
    if session.get("amount_total") is not None and int(session["amount_total"]) != amount + fee:
        log.warning("Stripe payment amount differs from what we asked: %s", session.get("id"))
        raise StripeError("The amount paid does not match the invoice request.")
    with transaction.atomic():
        inv = Invoice.objects.select_for_update().select_related("job__primary_contact").filter(pk=int(meta["invoice_id"])).first()
        if inv is None:
            raise StripeError("The invoice for this payment was not found.")
        if Payment.objects.filter(provider=PROVIDER, provider_ref=ref).exists():
            return "already recorded"
        over = amount > max(inv.balance_cents, 0)
        method = Payment.Method.ACH if meta.get("method") == "ach" else Payment.Method.CARD
        try:
            with transaction.atomic(), changelog.actor("Customer (online payment)"):
                Payment.objects.create(invoice=inv, method=method, amount_cents=amount, fee_cents=fee, received_at=timezone.localdate(),
                                       reference=f"Stripe {ref}", provider=PROVIDER, provider_ref=ref)
        except IntegrityError:
            return "already recorded"
    who = inv.job.primary_contact.name
    note = "\n\nThe invoice was already paid or paid down before this came in, so check whether a refund is needed." if over else ""
    estimate_share.notify_staff(f"Online payment: ${amount / 100:,.2f} from {who[:60]}",
                                f"{who} paid ${amount / 100:,.2f} by {'bank transfer' if method == Payment.Method.ACH else 'card'}"
                                + (f" (plus ${fee / 100:,.2f} card fee)" if fee else "") + f" on invoice {inv.pk}. It is recorded on the invoice.{note}")
    return "recorded"


def note_failed(session):
    meta = session.get("metadata") or {}
    inv = Invoice.objects.filter(pk=int(meta["invoice_id"])).select_related("job__primary_contact").first() if str(meta.get("invoice_id", "")).isdigit() else None
    who = inv.job.primary_contact.name if inv else "a customer"
    estimate_share.notify_staff(f"Bank payment failed: {who[:60]}", f"A bank transfer from {who} did not go through, so nothing was recorded. The invoice is still open. Ask them to try again or pay another way.")
    return "failed noted"


def webhook_address(request):
    return request.build_absolute_uri(reverse("stripe_webhook"))
