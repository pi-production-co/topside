"""Tests: Stripe online payments, piece 1 (checkout, signed webhook, settings)."""
import hashlib
import hmac
import json
import time
from datetime import date
from unittest import mock

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import stripe_pay as sp
from ..models import BrandSettings, Invoice, InvoiceLine, Payment, StripeSettings
from .common import DashboardBase

HOOK = "whsec_testsecret"


def sign(body, secret=HOOK, t=None):
    t = str(int(t if t is not None else time.time()))
    return f"t={t},v1=" + hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict("os.environ", {"STRIPE_SECRET_KEY": "sk_test_abc", "STRIPE_WEBHOOK_SECRET": HOOK})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.j = self.job("estimate", name="Pat Hayes", address="12 Oak St")
        self.j.primary_contact.email = "pat@example.com"
        self.j.primary_contact.save()
        self.inv = Invoice.objects.create(job=self.j, status="sent", sent_at=timezone.now())
        InvoiceLine.objects.create(invoice=self.inv, description="Roof", quantity=1, unit_price_cents=500000)
        self.s = StripeSettings.current()
        self.s.enabled = True
        self.s.save()

    def event(self, kind="checkout.session.completed", method="card", amount=500000, fee=0, pi="pi_1", status="paid", inv=None, total=None):
        meta = {"invoice_id": str((inv or self.inv).pk), "method": method, "amount_cents": str(amount), "fee_cents": str(fee)}
        return {"id": "evt_1", "type": kind, "data": {"object": {"id": "cs_1", "payment_intent": pi, "payment_status": status, "metadata": meta, "amount_total": total if total is not None else amount + fee}}}

    def hook(self, event, sig=None):
        body = json.dumps(event).encode()
        return self.client.post(reverse("stripe_webhook"), body, content_type="application/json", HTTP_STRIPE_SIGNATURE=sig or sign(body))


class WebhookTests(Base):
    def test_signed_card_payment_is_recorded_once(self):
        r = self.hook(self.event())
        self.assertEqual((r.status_code, r.json()["result"]), (200, "recorded"))
        p = Payment.objects.get()
        self.assertEqual((p.method, p.amount_cents, p.fee_cents, p.provider, p.provider_ref), ("card", 500000, 0, "stripe", "pi_1"))
        self.assertEqual(self.inv.balance_cents, 0)
        self.assertEqual(self.hook(self.event()).json()["result"], "already recorded")
        self.assertEqual(Payment.objects.count(), 1)

    def test_card_fee_is_kept_on_the_payment_not_the_invoice(self):
        self.hook(self.event(fee=1500))
        p = Payment.objects.get()
        self.assertEqual((p.amount_cents, p.fee_cents), (500000, 1500))
        self.assertEqual(self.inv.balance_cents, 0)

    def test_bank_transfer_waits_then_records(self):
        self.assertEqual(self.hook(self.event(method="ach", status="unpaid")).json()["result"], "waiting for the bank")
        self.assertEqual(Payment.objects.count(), 0)
        r = self.hook(self.event("checkout.session.async_payment_succeeded", method="ach"))
        self.assertEqual(r.json()["result"], "recorded")
        self.assertEqual(Payment.objects.get().method, "ach")

    def test_failed_bank_transfer_records_nothing_and_tells_the_office(self):
        BrandSettings.objects.update_or_create(pk=1, defaults={"company_email": "office@acme.test"})
        with mock.patch("core.estimates.email_ready", return_value=True):
            r = self.hook(self.event("checkout.session.async_payment_failed", method="ach"))
        self.assertEqual(r.json()["result"], "failed noted")
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 1)

    def test_bad_or_missing_signature_is_refused_and_records_nothing(self):
        ev = self.event()
        body = json.dumps(ev).encode()
        for sig in (None, "", "t=1,v1=bad", sign(body, secret="whsec_other"), sign(body, t=time.time() - 3600)):
            kw = {"HTTP_STRIPE_SIGNATURE": sig} if sig is not None else {}
            r = self.client.post(reverse("stripe_webhook"), body, content_type="application/json", **kw)
            self.assertEqual(r.status_code, 400)
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(self.client.get(reverse("stripe_webhook")).status_code, 405)

    def test_amount_mismatch_is_not_recorded_and_asks_stripe_to_retry(self):
        r = self.hook(self.event(total=1))
        self.assertEqual(r.status_code, 500)
        self.assertEqual(Payment.objects.count(), 0)

    def test_unknown_events_and_foreign_sessions_are_ignored(self):
        self.assertEqual(self.hook({"id": "e", "type": "charge.refunded", "data": {"object": {}}}).json()["result"], "ignored")
        ev = self.event()
        ev["data"]["object"]["metadata"] = {}
        self.assertEqual(self.hook(ev).json()["result"], "not ours")

    def test_paying_an_already_paid_invoice_is_recorded_and_flagged(self):
        Payment.objects.create(invoice=self.inv, method="check", amount_cents=500000, received_at=date.today())
        BrandSettings.objects.update_or_create(pk=1, defaults={"company_email": "office@acme.test"})
        with mock.patch("core.estimates.email_ready", return_value=True):
            self.hook(self.event())
        self.assertEqual(Payment.objects.filter(provider="stripe").count(), 1)
        self.assertIn("refund", mail.outbox[0].body)


class CheckoutTests(Base):
    def post(self, action):
        return self.client.post(reverse("invoice_public", args=[self.inv_token()]), {"action": action})

    def inv_token(self):
        from .. import invoice_share
        return invoice_share.ensure_token(self.inv)

    def test_card_button_makes_a_session_and_sends_the_customer_to_stripe(self):
        with mock.patch.object(sp, "_api", return_value={"url": "https://checkout.stripe.com/c/pay/x"}) as api:
            r = self.post("stripe_card")
        self.assertEqual((r.status_code, r["Location"]), (302, "https://checkout.stripe.com/c/pay/x"))
        data = api.call_args[0][2]
        self.assertEqual(data["payment_method_types"], ["card"])
        self.assertEqual(data["line_items"][0]["price_data"]["unit_amount"], 500000)
        self.assertEqual(len(data["line_items"]), 1)
        self.assertEqual(data["metadata"]["invoice_id"], str(self.inv.pk))
        self.assertEqual(data["customer_email"], "pat@example.com")
        self.assertEqual(Payment.objects.count(), 0)                  # nothing is recorded by clicking

    def test_card_fee_is_its_own_line_only_when_switched_on_and_never_for_bank(self):
        BrandSettings.objects.update_or_create(pk=1, defaults={"card_fee_pct": "3"})
        self.s.pass_card_fee = True
        self.s.save()
        with mock.patch.object(sp, "_api", return_value={"url": "https://checkout.stripe.com/x"}) as api:
            self.post("stripe_card")
            card = api.call_args[0][2]
            self.post("stripe_ach")
            ach = api.call_args[0][2]
        self.assertEqual([x["price_data"]["unit_amount"] for x in card["line_items"]], [500000, 15000])
        self.assertEqual(card["metadata"]["fee_cents"], "15000")
        self.assertEqual(ach["payment_method_types"], ["us_bank_account"])
        self.assertEqual(len(ach["line_items"]), 1)

    def test_page_shows_the_buttons_and_the_amounts(self):
        BrandSettings.objects.update_or_create(pk=1, defaults={"card_fee_pct": "3"})
        self.s.pass_card_fee = True
        self.s.save()
        r = self.client.get(reverse("invoice_public", args=[self.inv_token()]))
        self.assertContains(r, "inv-pay-stripe")
        self.assertContains(r, "Pay by card: $5,150.00")
        self.assertContains(r, "includes $150.00 card fee")
        self.assertContains(r, "Pay by bank transfer: $5,000.00")

    def test_only_enabled_methods_and_off_means_no_buttons(self):
        self.s.allow_ach = False
        self.s.save()
        self.assertEqual([o["method"] for o in sp.options(self.inv)], ["card"])
        self.s.enabled = False
        self.s.save()
        self.assertEqual(sp.options(self.inv), [])
        self.assertNotContains(self.client.get(reverse("invoice_public", args=[self.inv_token()])), "inv-pay-stripe")

    def test_no_keys_means_no_buttons(self):
        with mock.patch.dict("os.environ", {"STRIPE_SECRET_KEY": ""}):
            self.assertEqual(sp.options(self.inv), [])

    def test_unavailable_method_or_paid_or_void_invoice_cannot_start_a_payment(self):
        self.s.allow_ach = False
        self.s.save()
        with mock.patch.object(sp, "_api") as api:
            r = self.post("stripe_ach")
            self.assertEqual(r.status_code, 302)
            self.assertNotIn("stripe.com", r["Location"])
            self.inv.status = "void"
            self.inv.save()
            self.post("stripe_card")
        api.assert_not_called()

    def test_stripe_trouble_gives_a_plain_message_not_a_crash(self):
        with mock.patch.object(sp, "_api", side_effect=sp.StripeError("Could not reach Stripe.")):
            r = self.post("stripe_card")
            self.assertEqual(r.status_code, 302)
            page = self.client.get(r["Location"])
        self.assertContains(page, "could not start the payment")

    def test_return_banner_does_not_record_anything(self):
        r = self.client.get(reverse("invoice_public", args=[self.inv_token()]) + "?paid=1")
        self.assertContains(r, "being confirmed")
        self.assertEqual(Payment.objects.count(), 0)

    def test_qbo_link_is_hidden_while_stripe_is_on(self):
        Invoice.objects.filter(pk=self.inv.pk).update(qbo_pay_url="https://qbo.example/pay")
        with mock.patch("core.invoice_share.pay_url", return_value="https://qbo.example/pay"):
            page = self.client.get(reverse("invoice_public", args=[self.inv_token()]))
        self.assertNotContains(page, "qbo.example")


class SettingsTests(Base):
    def test_page_saves_and_never_shows_keys(self):
        r = self.client.get(reverse("stripe_settings"))
        self.assertContains(r, "found")
        self.assertNotContains(r, "sk_test_abc")
        self.assertNotContains(r, HOOK)
        self.client.post(reverse("stripe_settings"), {"do": "save", "allow_card": "1"})
        s = StripeSettings.current()
        self.assertEqual((s.enabled, s.allow_card, s.allow_ach, s.pass_card_fee), (False, True, False, False))

    def test_connection_test_reports_plainly(self):
        with mock.patch.object(sp, "_api", return_value={"business_profile": {"name": "P.I. Roofing"}}):
            r = self.client.post(reverse("stripe_settings"), {"do": "test"}, follow=True)
        self.assertContains(r, "P.I. Roofing (test mode)")
        with mock.patch.object(sp, "_api", side_effect=sp.StripeError("Invalid API Key")):
            r = self.client.post(reverse("stripe_settings"), {"do": "test"}, follow=True)
        self.assertContains(r, "Invalid API Key")

    def test_only_people_who_may_change_it(self):
        self.limited_user("view_invoice")
        self.assertEqual(self.client.get(reverse("stripe_settings")).status_code, 403)
        self.assertEqual(self.client.post(reverse("stripe_settings"), {"do": "save", "enabled": "1"}).status_code, 403)


class HelperTests(Base):
    def test_form_encoding_matches_stripes_format(self):
        self.assertEqual(sp._flat({"a": {"b": 1}, "c": [{"d": 2}, {"d": 3}], "e": ["x"]}), [("a[b]", 1), ("c[0][d]", 2), ("c[1][d]", 3), ("e[0]", "x")])

    def test_mode_from_the_key(self):
        self.assertEqual(sp.mode(), "test")
        with mock.patch.dict("os.environ", {"STRIPE_SECRET_KEY": "sk_live_x"}):
            self.assertEqual(sp.mode(), "live")
        with mock.patch.dict("os.environ", {"STRIPE_SECRET_KEY": ""}):
            self.assertEqual(sp.mode(), "")
