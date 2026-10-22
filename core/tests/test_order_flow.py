"""Tests: supplier PO emails and partial deliveries (r177)."""
# ruff: noqa
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail as djmail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import deliveries, order_flow as flow
from ..models import MaterialOrder, MaterialOrderLine, Note, OrderReceipt, Supplier
from .common import PhotoBase

MAIL = override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")


class Base(PhotoBase):
    def setUp(self):
        super().setUp()
        self.sup = Supplier.objects.create(name="Summit Supply", contact_name="Dana Lee", email="orders@summit.example", account_number="A-77")
        self.order = MaterialOrder.objects.create(job=self.job1, supplier=self.sup, status="placed", po_number="PO-9", placed_at=timezone.now(),
                                                  delivery_date=timezone.localdate() + timedelta(days=2), delivery_window="7-10am")
        self.l1 = MaterialOrderLine.objects.create(order=self.order, description="Shingles", quantity=Decimal("60"), unit="bundles")
        self.l2 = MaterialOrderLine.objects.create(order=self.order, description="Ridge cap", quantity=Decimal("10"), unit="bundles")
        self.boss = get_user_model().objects.create_superuser("poboss", "b@x.com", "pw")
        self.client.force_login(self.boss)
        p = mock.patch("core.estimates.email_ready", return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def post(self, **kw):
        return self.client.post(reverse("order_action", args=[self.order.pk]), kw, follow=True)


class ReceiveRules(Base):
    def test_partial_then_complete(self):
        flow.receive(self.order, {self.l1.pk: Decimal("40")}, self.boss)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "partial")
        rows = {r["line"].pk: r for r in flow.line_rows(self.order)}
        self.assertEqual((rows[self.l1.pk]["got"], rows[self.l1.pk]["left"]), (Decimal("40"), Decimal("20")))
        self.assertEqual(flow.lines_left(self.order), 2)
        flow.receive(self.order, {self.l1.pk: Decimal("20"), self.l2.pk: Decimal("10")}, self.boss)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "delivered")
        self.assertIsNotNone(self.order.delivered_at)

    def test_cannot_over_receive_or_receive_nothing(self):
        with self.assertRaises(flow.OrderFlowError):
            flow.receive(self.order, {self.l1.pk: Decimal("61")})
        with self.assertRaises(flow.OrderFlowError):
            flow.receive(self.order, {self.l1.pk: Decimal("0")})
        self.assertEqual(OrderReceipt.objects.count(), 0)

    def test_draft_and_delivered_cannot_receive(self):
        self.order.status = "draft"
        self.order.save()
        with self.assertRaises(flow.OrderFlowError):
            flow.receive(self.order, {self.l1.pk: Decimal("1")})
        self.order.status = "delivered"
        self.order.save()
        with self.assertRaises(flow.OrderFlowError):
            flow.receive(self.order, {self.l1.pk: Decimal("1")})

    def test_receive_all_and_marked_delivered_counts_as_all(self):
        flow.receive(self.order, {self.l1.pk: Decimal("10")})
        flow.receive_all(self.order, self.boss)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "delivered")
        self.assertEqual(flow.lines_left(self.order), 0)
        other = MaterialOrder.objects.create(job=self.job1, supplier=self.sup, status="delivered")
        MaterialOrderLine.objects.create(order=other, description="X", quantity=Decimal("3"))
        self.assertEqual(flow.lines_left(other), 0)

    def test_undo_last_goes_back(self):
        flow.receive(self.order, {self.l1.pk: Decimal("10")})
        flow.receive(self.order, {self.l1.pk: Decimal("5")})
        flow.undo_last(self.order)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "partial")
        flow.undo_last(self.order)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "placed")
        with self.assertRaises(flow.OrderFlowError):
            flow.undo_last(self.order)

    def test_rest_date_moves_delivery_date(self):
        rest = timezone.localdate() + timedelta(days=9)
        flow.receive(self.order, {self.l1.pk: Decimal("5")}, rest_date=rest)
        self.order.refresh_from_db()
        self.assertEqual(self.order.delivery_date, rest)

    def test_partial_stays_open_on_board_and_flags_missing_date(self):
        flow.receive(self.order, {self.l1.pk: Decimal("5")})
        self.order.refresh_from_db()
        self.order.delivery_date = None
        self.order.save()
        info = deliveries.classify(self.order)
        self.assertEqual(info["state"], "partial")
        self.assertTrue(info["bad"])
        self.assertIn(self.order.pk, [r["order"].pk for _, _, rows in deliveries.board()["groups"] for r in rows])

    def test_partial_past_date_is_late(self):
        flow.receive(self.order, {self.l1.pk: Decimal("5")})
        self.order.refresh_from_db()
        self.order.delivery_date = timezone.localdate() - timedelta(days=2)
        self.order.save()
        self.assertEqual(deliveries.classify(self.order)["state"], "late")


class EmailRules(Base):
    @MAIL
    def test_email_sends_po_without_prices_and_marks_placed(self):
        self.order.status = "draft"
        self.order.save()
        self.l1.unit_cost_cents = 123456
        self.l1.save()
        placed = flow.send_email(self.order, "orders@summit.example", "", "", self.boss, True)
        self.assertTrue(placed)
        m = djmail.outbox[0]
        self.assertIn("PO-9", m.subject)
        self.assertIn("Shingles", m.body)
        self.assertIn("7-10am", m.body)
        self.assertNotIn("1234.56", m.body + m.alternatives[0][0])
        self.order.refresh_from_db()
        self.assertEqual((self.order.status, self.order.emailed_to), ("placed", "orders@summit.example"))
        self.assertTrue(Note.objects.filter(job=self.job1, body__contains="Emailed purchase order").exists())

    @MAIL
    def test_email_not_placed_when_unchecked_or_already_placed(self):
        self.order.status = "draft"
        self.order.save()
        self.assertFalse(flow.send_email(self.order, "a@b.com", "", "", self.boss, False))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "draft")

    @MAIL
    def test_bad_address_and_no_mail_setup(self):
        with self.assertRaises(flow.OrderFlowError):
            flow.send_email(self.order, "nope", "", "")
        with mock.patch("core.estimates.email_ready", return_value=False):
            with self.assertRaises(flow.OrderFlowError):
                flow.send_email(self.order, "a@b.com", "", "")
        self.assertEqual(len(djmail.outbox), 0)

    def test_failed_send_changes_nothing(self):
        self.order.status = "draft"
        self.order.save()
        with mock.patch("core.order_flow.EmailMultiAlternatives.send", side_effect=OSError("down")):
            with self.assertRaises(flow.OrderFlowError):
                flow.send_email(self.order, "a@b.com", "", "", self.boss, True)
        self.order.refresh_from_db()
        self.assertEqual((self.order.status, self.order.emailed_at), ("draft", None))


class PageTests(Base):
    def test_page_shows_lines_and_forms(self):
        r = self.client.get(reverse("order_page", args=[self.order.pk]))
        self.assertContains(r, "Shingles")
        self.assertContains(r, "Record this delivery")
        self.assertContains(r, "orders@summit.example")

    def test_receive_through_the_page(self):
        r = self.post(act="receive", **{f"qty_{self.l1.pk}": "30", "note": "Truck 1"})
        self.assertContains(r, "partly delivered")
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "partial")
        self.assertContains(self.client.get(reverse("order_page", args=[self.order.pk])), "Truck 1")
        r = self.post(act="receive_all")
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "delivered")

    def test_over_receive_shows_message(self):
        r = self.post(act="receive", **{f"qty_{self.l2.pk}": "11"})
        self.assertContains(r, "only 10 still to come")

    @MAIL
    def test_email_through_the_page(self):
        r = self.post(act="email", to="orders@summit.example", subject="", message="")
        self.assertContains(r, "Emailed to orders@summit.example")
        self.assertEqual(len(djmail.outbox), 1)

    def test_permissions(self):
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(reverse("order_page", args=[self.order.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("order_action", args=[self.order.pk]), {"act": "receive_all"}).status_code, 403)
