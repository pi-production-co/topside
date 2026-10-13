"""Tests: card fee on phone payments (r111)."""
# ruff: noqa
from datetime import date
from decimal import Decimal

from .common import EstimateBase, Invoice, InvoiceLine, Payment, reverse, timezone
from .. import card_fee
from ..models import BrandSettings


class FeeMathTests(EstimateBase):
    def test_fee_rounds_half_up_to_the_cent(self):
        self.assertEqual(card_fee.fee_for(100000, Decimal("3")), 3000)
        self.assertEqual(card_fee.fee_for(1050, Decimal("3")), 32)      # 31.5 -> 32
        self.assertEqual(card_fee.fee_for(1, Decimal("3")), 0)
        self.assertEqual(card_fee.fee_for(100000, Decimal("0")), 0)
        self.assertEqual(card_fee.fee_for(-500, Decimal("3")), 0)

    def test_pct_text(self):
        self.assertEqual(card_fee.pct_text(Decimal("3.00")), "3%")
        self.assertEqual(card_fee.pct_text(Decimal("2.9")), "2.9%")

    def test_setting_defaults_to_off(self):
        self.assertEqual(card_fee.pct(), Decimal("0"))


class PaymentBase(EstimateBase):
    def setUp(self):
        super().setUp()
        self.inv = Invoice.objects.create(job=self.job, kind="final", status="sent")
        InvoiceLine.objects.create(invoice=self.inv, description="Roof", quantity=1, unit_price_cents=500000)
        self.url = reverse("payment_new", args=[self.inv.pk])

    def fee_on(self, pct="3"):
        b = BrandSettings.objects.get(pk=1)
        b.card_fee_pct = Decimal(pct)
        b.save()

    def post(self, **extra):
        data = {"method": "card", "amount": "1000.00", "date": "2026-10-13", "reference": "", "fee": "", **extra}
        return self.client.post(self.url, data)


class PageTests(PaymentBase):
    def test_page_shows_balance_and_no_fee_box_logic_when_off(self):
        r = self.client.get(self.url)
        self.assertContains(r, "5,000.00")
        self.assertNotContains(r, 'id="fee-box"')

    def test_fee_box_appears_when_a_percent_is_set(self):
        self.fee_on()
        r = self.client.get(self.url)
        self.assertContains(r, 'id="fee-box"')
        self.assertContains(r, "Card fee (3%)")

    def test_print_page_links_to_record_a_payment(self):
        r = self.client.get(reverse("invoice_print", args=[self.inv.pk]))
        self.assertContains(r, 'id="record-payment-link"')
        self.assertContains(r, self.url)

    def test_void_invoice_cannot_take_payment(self):
        self.inv.status = "void"
        self.inv.save()
        r = self.client.post(self.url, {"method": "check", "amount": "10", "date": "2026-10-13"})
        self.assertContains(r, "void")
        self.assertEqual(Payment.objects.count(), 0)

    def test_unknown_invoice_is_404(self):
        self.assertEqual(self.client.get(reverse("payment_new", args=[99999])).status_code, 404)

    def test_laborer_cannot_open_it(self):
        self.client.force_login(self.laborer)
        self.assertIn(self.client.get(self.url).status_code, (302, 403))


class RecordTests(PaymentBase):
    def test_card_payment_with_fee_off_has_no_fee(self):
        r = self.post()
        self.assertEqual(r.status_code, 302)
        p = Payment.objects.get()
        self.assertEqual((p.amount_cents, p.fee_cents, p.method), (100000, 0, "card"))

    def test_card_payment_adds_the_fee_on_top(self):
        self.fee_on()
        self.post()
        p = Payment.objects.get()
        self.assertEqual((p.amount_cents, p.fee_cents), (100000, 3000))
        self.assertEqual(self.inv.paid_cents, 100000)
        self.assertEqual(self.inv.balance_cents, 400000)          # the fee never touches the invoice
        self.assertEqual(self.inv.total_cents, 500000)

    def test_success_message_says_what_to_charge(self):
        self.fee_on()
        r = self.client.post(self.url, {"method": "card", "amount": "1000.00", "date": "2026-10-13"}, follow=True)
        self.assertContains(r, "$1,030.00")
        self.assertContains(r, "$30.00 card fee")

    def test_fee_can_be_overridden(self):
        self.fee_on()
        self.post(fee="28.50")
        self.assertEqual(Payment.objects.get().fee_cents, 2850)

    def test_no_fee_for_check_or_cash(self):
        self.fee_on()
        for method in ("check", "cash", "ach"):
            self.post(method=method, amount="100")
        self.assertEqual(sum(p.fee_cents for p in Payment.objects.all()), 0)
        self.assertEqual(Payment.objects.count(), 3)

    def test_overpayment_refused(self):
        r = self.post(amount="5000.01")
        self.assertContains(r, "more than the $5,000.00 still owed")
        self.assertEqual(Payment.objects.count(), 0)

    def test_bad_amounts_refused(self):
        for bad in ("", "abc", "0", "-5"):
            r = self.post(amount=bad)
            self.assertContains(r, 'id="payment-error"', msg_prefix=bad)
        self.assertEqual(Payment.objects.count(), 0)

    def test_bad_method_and_date_refused(self):
        self.assertContains(self.post(method="barter"), "Choose how")
        self.assertContains(self.post(date="nope"), "Choose the date")
        self.assertEqual(Payment.objects.count(), 0)

    def test_absurd_fee_refused(self):
        self.fee_on()
        self.assertContains(self.post(fee="2000"), "fee looks too big")

    def test_logged_and_recorded_by(self):
        self.post()
        self.assertEqual(Payment.objects.get().recorded_by, self.boss)

    def test_fee_shows_on_the_printed_invoice(self):
        self.fee_on()
        self.post()
        r = self.client.get(reverse("invoice_print", args=[self.inv.pk]))
        self.assertContains(r, "card fee")
        self.assertContains(r, "$30.00")
