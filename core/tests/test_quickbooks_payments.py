"""Tests: pull payments from QuickBooks (r103), with Intuit's replies simulated."""
# ruff: noqa
import json
import urllib.parse
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from .common import PipelineTestBase, date, reverse
from .test_quickbooks_connect import KEYS, reply
from .. import qbo_payments


def pay(pid, invoice_ids_amounts, when="2026-08-10", method="Check", ref="", unapplied=0, total=None):
    lines = [{"Amount": amt, "LinkedTxn": [{"TxnId": iid, "TxnType": "Invoice"}]} for iid, amt in invoice_ids_amounts]
    return {"Id": pid, "TxnDate": when, "TotalAmt": total if total is not None else sum(a for _, a in invoice_ids_amounts) + unapplied,
            "UnappliedAmt": unapplied, "CustomerRef": {"name": "Hayes, Pat and Sam:Gutter 2026.07.16"},
            "PaymentMethodRef": {"name": method} if method else None, "PaymentRefNum": ref, "Line": lines}


class Router:
    """Answers Intuit queries by entity: {'Payment': [...], 'Invoice': [...]}."""
    def __init__(self, data):
        self.data, self.sql = data, []

    def __call__(self, method, url, headers=None, data=None, timeout=25):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("query", [""])[0]
        self.sql.append(q)
        for entity, docs in self.data.items():
            if f"from {entity} " in q:
                return reply(200, {"QueryResponse": {entity: docs}})
        return reply(200, {"QueryResponse": {}})


@override_settings(**KEYS)
class QboPaymentsBase(PipelineTestBase):
    def setUp(self):
        super().setUp()
        from .. import qbo_api
        from ..models import Invoice, InvoiceLine, QboConnection
        self.api, self.Invoice = qbo_api, Invoice
        qbo_api._discovery_cache.clear()
        c = QboConnection.current()
        c.realm_id, c.environment, c.status = "9130", "sandbox", "connected"
        c.access_token, c.refresh_token = qbo_api.encrypt("A"), qbo_api.encrypt("R")
        c.access_expires_at = timezone.now() + timedelta(minutes=50)
        c.save()
        self.hayes = self.job("scheduled", name="Pat and Sam Hayes", address="1 Oak St")
        self.inv = Invoice.objects.create(job=self.hayes, status="sent", sent_at=timezone.now(), source_ref="46146")
        InvoiceLine.objects.create(invoice=self.inv, description="Gutters", quantity=1, unit_price_cents=100000)
        self.client.force_login(self.boss)

    def serve(self, payments, invoices=None):
        invoices = invoices if invoices is not None else [{"Id": "9", "DocNumber": "46146"}]
        r = Router({"Payment": payments, "Invoice": invoices})
        p = mock.patch.object(self.api, "_http", r)
        p.start()
        self.addCleanup(p.stop)
        return r

    def pull(self, since="2026-01-01"):
        return self.client.post(reverse("qbo_payments"), {"do": "pull", "since": since})

    def save(self):
        return self.client.post(reverse("qbo_payments"), {"do": "save"}, follow=True)


class PaymentMethodTests(PipelineTestBase):
    def test_quickbooks_method_names_map_to_topside_methods(self):
        M = qbo_payments.Payment.Method
        for name, want in (("Check", M.CHECK), ("Credit Card", M.CARD), ("Visa", M.CARD), ("Cash", M.CASH), ("eCheck", M.ACH), ("ACH", M.ACH),
                           ("Bank transfer", M.ACH), ("Insurance check", M.INSURANCE_CHECK), ("", M.CHECK), (None, M.CHECK), ("Mystery", M.CHECK)):
            self.assertEqual(qbo_payments.method_for(name), want, name)


class PullPaymentsTests(QboPaymentsBase):
    def test_a_payment_is_previewed_then_saved_on_the_matching_invoice(self):
        self.serve([pay("100", [("9", 400.00)], method="Credit Card", ref="ch_123")])
        r = self.pull()
        self.assertContains(r, "qbop-preview")
        self.assertContains(r, "46146")
        self.assertContains(r, "$400.00")
        self.assertEqual(self.inv.payments.count(), 0)                       # nothing saved until confirmed
        r = self.save()
        self.assertContains(r, "1 payments saved ($400.00)")
        p = self.inv.payments.get()
        self.assertEqual((p.method, p.amount_cents, p.received_at, p.reference, p.provider, p.provider_ref, p.recorded_by), ("card", 40000, date(2026, 8, 10), "ch_123", "quickbooks", "100:9", self.boss))
        self.inv.refresh_from_db()
        self.assertEqual((self.inv.qbo_id, self.inv.balance_cents), ("9", 60000))

    def test_pulling_twice_never_counts_a_payment_twice(self):
        self.serve([pay("100", [("9", 400.00)])])
        self.pull(); self.save()
        r = self.pull()
        self.assertContains(r, "1 already in Topside")
        self.assertNotContains(r, "qbop-save")
        self.save()
        self.assertEqual(self.inv.payments.count(), 1)

    def test_saving_a_stale_preview_twice_is_safe(self):
        self.serve([pay("100", [("9", 400.00)])])
        self.pull()
        self.save()
        plan = qbo_payments.build(*[[pay("100", [("9", 400.00)])], [{"Id": "9", "DocNumber": "46146"}]])[0]
        plan[0]["status"] = "ready"                                           # as if the old preview were replayed
        made = qbo_payments.apply(plan)
        self.assertEqual(made.get("duplicates"), 1)
        self.assertEqual(self.inv.payments.count(), 1)

    def test_one_payment_split_over_two_invoices_makes_two_payments(self):
        from ..models import Invoice
        other = Invoice.objects.create(job=self.hayes, status="sent", sent_at=timezone.now(), source_ref="46147")
        self.serve([pay("100", [("9", 300.00), ("10", 200.00)])], [{"Id": "9", "DocNumber": "46146"}, {"Id": "10", "DocNumber": "46147"}])
        self.pull(); self.save()
        self.assertEqual((self.inv.payments.get().amount_cents, other.payments.get().amount_cents), (30000, 20000))
        self.assertEqual({p.provider_ref for p in __import__("core.models", fromlist=["Payment"]).Payment.objects.all()}, {"100:9", "100:10"})

    def test_an_invoice_is_matched_by_quickbooks_id_before_number(self):
        self.Invoice.objects.filter(pk=self.inv.pk).update(qbo_id="9", source_ref="")
        self.serve([pay("100", [("9", 400.00)])], [{"Id": "9", "DocNumber": "SOMETHING-ELSE"}])
        self.pull(); self.save()
        self.assertEqual(self.inv.payments.count(), 1)

    def test_unknown_or_void_invoices_are_listed_and_never_saved(self):
        self.Invoice.objects.filter(pk=self.inv.pk).update(status="void")
        self.serve([pay("100", [("9", 400.00)]), pay("101", [("77", 50.00)])], [{"Id": "9", "DocNumber": "46146"}, {"Id": "77", "DocNumber": "99999"}])
        r = self.pull()
        self.assertContains(r, "2 could not be matched")
        self.assertContains(r, "the Topside invoice is void")
        self.assertContains(r, "no Topside invoice with this number")
        self.assertNotContains(r, "qbop-save")
        self.assertEqual(self.client.post(reverse("qbo_payments"), {"do": "save"}, follow=True).status_code, 200)
        self.assertEqual(self.inv.payments.count(), 0)

    def test_two_topside_invoices_with_one_number_are_not_guessed(self):
        from ..models import Invoice
        Invoice.objects.create(job=self.hayes, status="sent", sent_at=timezone.now(), source_ref="46146")
        self.serve([pay("100", [("9", 400.00)])])
        r = self.pull()
        self.assertContains(r, "1 could not be matched")

    def test_unapplied_money_and_payments_with_no_invoice_are_reported_not_saved(self):
        self.serve([pay("100", [("9", 400.00)], unapplied=250.00),
                    {"Id": "101", "TxnDate": "2026-08-11", "TotalAmt": 75.0, "UnappliedAmt": 75.0, "CustomerRef": {"name": "X"}, "Line": []}])
        r = self.pull()
        self.assertContains(r, "1 not tied to an invoice")
        self.assertContains(r, "$325.00 of unapplied money")
        self.save()
        self.assertEqual(self.inv.payments.get().amount_cents, 40000)

    def test_it_asks_quickbooks_for_payments_since_the_date_and_the_invoices_by_id(self):
        r = self.serve([pay("100", [("9", 400.00)])])
        self.pull(since="2026-03-01")
        self.assertTrue(any("from Payment" in q and "TxnDate >= '2026-03-01'" in q for q in r.sql))
        self.assertTrue(any("from Invoice" in q and "Id IN ('9')" in q for q in r.sql))

    def test_only_reads_from_quickbooks(self):
        r = self.serve([pay("100", [("9", 400.00)])])
        calls = []
        orig = r.__call__
        with mock.patch.object(self.api, "_http", side_effect=lambda m, *a, **k: (calls.append(m), orig(m, *a, **k))[1]):
            self.pull()
        self.assertTrue(calls and set(calls) == {"GET"})


class EstimatedPaymentTests(QboPaymentsBase):
    def setUp(self):
        super().setUp()
        from ..models import Payment
        self.Payment = Payment
        self.est = Payment.objects.create(invoice=self.inv, method="check", amount_cents=40000, received_at=date(2026, 7, 30), reference=qbo_payments.ESTIMATE_NOTE)

    def test_real_payments_that_cover_the_estimate_replace_it(self):
        self.serve([pay("100", [("9", 250.00)], when="2026-08-01"), pay("101", [("9", 150.00)], when="2026-08-09", method="Credit Card")])
        r = self.pull()
        self.assertContains(r, "replaces the estimated payment of $400.00")
        self.save()
        amounts = sorted(self.inv.payments.values_list("amount_cents", flat=True))
        self.assertEqual(amounts, [15000, 25000])
        self.assertFalse(self.Payment.objects.filter(reference=qbo_payments.ESTIMATE_NOTE).exists())
        self.assertEqual(self.inv.balance_cents, 100000 - 40000)

    def test_smaller_real_payments_leave_the_estimate_alone(self):
        self.serve([pay("100", [("9", 100.00)])])
        r = self.pull()
        self.assertContains(r, "left alone")
        self.assertNotContains(r, "qbop-save")
        self.save()
        self.assertEqual(list(self.inv.payments.values_list("amount_cents", flat=True)), [40000])

    def test_hand_typed_payments_are_never_replaced(self):
        self.Payment.objects.filter(pk=self.est.pk).update(reference="Check 1234")
        self.serve([pay("100", [("9", 400.00)])])
        self.pull(); self.save()
        self.assertEqual(self.inv.payments.count(), 2)                       # the typed check stays; no guessing


class PaymentsPageAccessTests(QboPaymentsBase):
    def test_only_owners_may_open_it(self):
        self.client.force_login(self.laborer) if hasattr(self, "laborer") else None
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_user("plain", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertIn(self.client.get(reverse("qbo_payments")).status_code, (302, 403))
        self.assertIn(self.client.post(reverse("qbo_payments"), {"do": "pull"}).status_code, (302, 403))

    def test_not_connected_shows_a_pointer_and_does_nothing(self):
        from ..models import QboConnection
        QboConnection.objects.update(status="disconnected")
        r = self.client.post(reverse("qbo_payments"), {"do": "pull"})
        self.assertContains(r, "qbop-not-connected")

    @override_settings(DEMO_MODE=True)
    def test_the_demo_never_connects(self):
        r = self.client.get(reverse("qbo_payments"))
        self.assertContains(r, "qbop-demo")
        self.assertNotContains(r, "qbop-form")

    def test_a_connection_problem_shows_the_reason_and_changes_nothing(self):
        bad = mock.patch.object(self.api, "_http", lambda *a, **k: reply(400, {"Fault": {"Error": [{"Message": "Bad query"}]}}, "tid-bad"))
        bad.start(); self.addCleanup(bad.stop)
        r = self.client.post(reverse("qbo_payments"), {"do": "pull"}, follow=True)
        self.assertContains(r, "tid-bad")
        self.assertEqual(self.inv.payments.count(), 0)

    def test_the_links_are_on_the_connection_and_import_pages(self):
        self.assertContains(self.client.get(reverse("qbo_connection")), "qbo-pull-payments-link")
        self.assertContains(self.client.get(reverse("qbo_import")), "qbo-payments-link")

    def test_an_expired_preview_is_refused_politely(self):
        r = self.save()
        self.assertContains(r, "preview has expired")
