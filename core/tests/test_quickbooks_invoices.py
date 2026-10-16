"""Tests: sending invoices to QuickBooks (r104), with a simulated QuickBooks company."""
# ruff: noqa
import json
import re
import urllib.parse
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from .common import EstimateBase, Invoice, InvoiceLine, BROWSER, reverse
from .test_quickbooks_connect import KEYS, reply
from .. import invoice_share as ish
from .. import qbo_invoices as qi


def fault(status, message, detail=""):
    return reply(status, {"Fault": {"Error": [{"Message": message, "Detail": detail}], "type": "ValidationFault"}})


class QB:
    """A tiny pretend QuickBooks company. Records every POST."""
    def __init__(self):
        self.customers, self.invoices, self.posts, self.requests = [], {}, [], []
        self.items = [{"Id": "I1", "Name": "Services", "Active": True}, {"Id": "I2", "Name": "Sales tax", "Active": True}]
        self.down = False
        self.reject_online = False
        self.give_link = True
        self.seen = {}
        self.n = 100

    def add_customer(self, name, parent=None):
        self.n += 1
        row = {"Id": str(self.n), "DisplayName": name, "Job": bool(parent)}
        if parent:
            row["ParentRef"] = {"value": parent}
        self.customers.append(row)
        return row

    def __call__(self, method, url, headers=None, data=None, timeout=25):
        if self.down:
            raise OSError("down")
        parsed = urllib.parse.urlparse(url)
        path = parsed.path.split("/v3/company/9130/", 1)[1]
        q = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        self.requests.append((method, path, q))
        if method == "GET":
            if path == "query":
                sql = q["query"]
                entity = re.search(r"from (\w+)", sql).group(1)
                m = re.search(r"= '((?:[^'\\]|\\.)*)'", sql)
                want = re.sub(r"\\(.)", r"\1", m.group(1)) if m else None
                rows = self.customers if entity == "Customer" else self.items
                key = "DisplayName" if entity == "Customer" else "Name"
                return reply(200, {"QueryResponse": {entity: [r for r in rows if r[key] == want]}})
            if path.startswith("invoice/"):
                inv = dict(self.invoices[path.split("/")[1]])
                if q.get("include") == "invoiceLink" and self.give_link:
                    inv["InvoiceLink"] = "https://connect.intuit.com/portal/pay/" + inv["Id"]
                return reply(200, {"Invoice": inv})
            return reply(404, None)
        body = json.loads(data.decode())
        self.posts.append((path, body, q))
        rid = q.get("requestid")
        if rid and rid in self.seen:
            return self.seen[rid]
        if path == "customer":
            row = self.add_customer(body["DisplayName"], (body.get("ParentRef") or {}).get("value"))
            row.update({k: v for k, v in body.items() if k not in row})
            out = reply(200, {"Customer": row})
        elif path == "invoice" and q.get("operation") == "void":
            inv = self.invoices[body["Id"]]
            if body["SyncToken"] != inv["SyncToken"]:
                return fault(400, "Stale Object Error", "SyncToken mismatch")
            inv.update({"SyncToken": str(int(inv["SyncToken"]) + 1), "Voided": True})
            out = reply(200, {"Invoice": inv})
        elif path == "invoice":
            if body["CustomerRef"]["value"] not in {c["Id"] for c in self.customers}:
                return fault(400, "Invalid Reference Id", "Customer does not exist")
            if self.reject_online and "AllowOnlineCreditCardPayment" in body:
                return fault(400, "Online payments are not enabled for this company")
            if "Id" in body:
                inv = self.invoices[body["Id"]]
                if body["SyncToken"] != inv["SyncToken"]:
                    return fault(400, "Stale Object Error", "SyncToken mismatch")
                inv.update(body)
                inv["SyncToken"] = str(int(inv["SyncToken"]) + 1)
            else:
                self.n += 1
                inv = {"Id": str(self.n), "SyncToken": "0", **body}
                self.invoices[inv["Id"]] = inv
            out = reply(200, {"Invoice": inv})
        else:
            out = reply(404, None)
        if rid:
            self.seen[rid] = out
        return out

    def posts_to(self, path):
        return [p for p in self.posts if p[0] == path]


@override_settings(**KEYS)
class QbInvoiceBase(EstimateBase):
    def setUp(self):
        super().setUp()
        from .. import qbo_api
        from ..models import QboConnection
        self.api = qbo_api
        qbo_api._discovery_cache.clear()
        for target in (mock.patch.object(qbo_api, "_sleep", lambda s: None),):
            target.start()
            self.addCleanup(target.stop)
        c = QboConnection.current()
        c.realm_id, c.environment, c.status = "9130", "sandbox", "connected"
        c.access_token, c.refresh_token = qbo_api.encrypt("A"), qbo_api.encrypt("R")
        c.access_expires_at = timezone.now() + timedelta(minutes=50)
        c.push_invoices = True
        c.save()
        self.contact.name = "Pat and Sam Hayes"
        self.contact.save()
        self.job.sold_at = date(2026, 7, 16)
        self.job.name = ""            # an older job with no name of its own
        self.job.save()
        self.qb = QB()
        p = mock.patch.object(qbo_api, "_http", self.qb)
        p.start()
        self.addCleanup(p.stop)
        self.inv = Invoice.objects.create(job=self.job, kind="final", status="draft", tax_rate=Decimal("0.1"), due_date=date(2026, 8, 20))
        InvoiceLine.objects.create(invoice=self.inv, description="Full re-roof", quantity=1, unit_price_cents=100000)
        InvoiceLine.objects.create(invoice=self.inv, description="Pipe boots", quantity=Decimal("4"), unit_price_cents=2500)

    def sent(self):
        self.inv.status, self.inv.sent_at = "sent", timezone.now()
        self.inv.save()
        return Invoice.objects.get(pk=self.inv.pk)

    def fresh(self):
        return Invoice.objects.get(pk=self.inv.pk)

    def setting(self, **kw):
        from ..models import QboConnection
        QboConnection.objects.filter(pk=QboConnection.current().pk).update(**kw)


class NamingTests(QbInvoiceBase):
    def test_people_are_filed_last_name_first(self):
        from ..models import Contact
        for typed, want in (("Pat and Sam Hayes", "Hayes, Pat and Sam"), ("Pat Hayes", "Hayes, Pat"), ("Hayes, Pat", "Hayes, Pat"),
                            ("Acme Holdings LLC", "Acme Holdings LLC"), ("Hope Church", "Hope Church"), ("Unit 5 Tenants", "Unit 5 Tenants"),
                            ("Cher", "Cher"), ("  Pat   Hayes ", "Hayes, Pat")):
            self.assertEqual(qi.customer_name(Contact(name=typed)), want, typed)

    def test_job_name_uses_the_sold_date_then_the_created_date(self):
        self.assertEqual(qi.job_name(self.job, "Roofing"), "Roofing 2026.07.16")
        self.job.sold_at = None
        self.assertEqual(qi.job_name(self.job, "Re-roof"), f"Re-roof {timezone.localdate(self.job.created_at):%Y.%m.%d}")


    def test_a_named_job_is_filed_under_its_own_name(self):
        self.job.name = "Re-roof 2026.10.02"
        self.assertEqual(qi.job_name(self.job, "Roofing"), "Re-roof 2026.10.02")


class PushTests(QbInvoiceBase):
    def test_a_sent_invoice_makes_the_customer_the_job_and_the_invoice(self):
        inv = self.sent()
        r = qi.push(inv)
        self.assertEqual((r["ok"], r["action"]), (True, "created"), r)
        cust, job = self.qb.posts_to("customer")
        self.assertEqual(cust[1]["DisplayName"], "Hayes, Pat and Sam")
        self.assertEqual(cust[1]["PrimaryEmailAddr"]["Address"], "pat@example.com")
        self.assertEqual((job[1]["DisplayName"], job[1]["Job"], job[1]["ParentRef"]["value"], job[1]["BillWithParent"]), ("Roofing 2026.07.16", True, "101", True))
        body = self.qb.posts_to("invoice")[0][1]
        self.assertEqual((body["DocNumber"], body["CustomerRef"]["value"], body["DueDate"]), (f"INV-{inv.pk:04d}", "102", "2026-08-20"))
        self.assertEqual(body["EmailStatus"], "NotSet")                         # QuickBooks must not email the customer by itself
        lines = body["Line"]
        self.assertEqual([ln["Description"] for ln in lines], ["Full re-roof", "Pipe boots", "Sales tax (10%)"])
        self.assertEqual([ln["Amount"] for ln in lines], [1000.0, 100.0, 110.0])
        self.assertEqual([ln["SalesItemLineItemDetail"]["ItemRef"]["value"] for ln in lines], ["I1", "I1", "I2"])
        self.assertEqual((lines[1]["SalesItemLineItemDetail"]["Qty"], lines[1]["SalesItemLineItemDetail"]["UnitPrice"]), (4.0, 25.0))
        self.assertAlmostEqual(sum(ln["Amount"] for ln in lines), inv.total_cents / 100)   # QuickBooks total equals what the customer sees
        inv = self.fresh()
        self.assertEqual((inv.qbo_id, inv.source_ref, inv.qbo_error), (inv.qbo_id, f"INV-{inv.pk:04d}", ""))
        self.assertTrue(inv.qbo_id and inv.qbo_hash and inv.qbo_synced_at)
        self.assertEqual((inv.job.primary_contact.qbo_id, inv.job.qbo_id), ("101", "102"))
        self.assertEqual(inv.qbo_pay_url, f"https://connect.intuit.com/portal/pay/{inv.qbo_id}")

    def test_every_post_carries_a_request_id(self):
        qi.push(self.sent())
        for path, body, q in self.qb.posts:
            self.assertTrue(q.get("requestid"), path)

    def test_an_existing_customer_is_used_even_when_filed_the_other_way_round(self):
        self.qb.add_customer("Pat and Sam Hayes")                                # the typed order
        qi.push(self.sent())
        self.assertEqual([p[1]["DisplayName"] for p in self.qb.posts_to("customer")], ["Roofing 2026.07.16"])
        self.assertEqual(self.qb.posts_to("customer")[0][1]["ParentRef"]["value"], "101")

    def test_an_existing_job_under_the_same_customer_is_reused(self):
        parent = self.qb.add_customer("Hayes, Pat and Sam")
        self.qb.add_customer("Roofing 2026.07.16", parent["Id"])
        qi.push(self.sent())
        self.assertEqual(self.qb.posts_to("customer"), [])
        self.assertEqual(self.qb.posts_to("invoice")[0][1]["CustomerRef"]["value"], "102")

    def test_a_same_named_job_under_another_customer_is_not_reused(self):
        other = self.qb.add_customer("Smith, Jo")
        self.qb.add_customer("Roofing 2026.07.16", other["Id"])
        qi.push(self.sent())
        self.assertEqual(self.qb.posts_to("invoice")[0][1]["CustomerRef"]["value"], "104")

    def test_names_with_apostrophes_and_colons_are_safe(self):
        self.contact.name = "Pat O'Brien: Rentals"
        self.contact.save()
        qi.push(self.sent())
        self.assertNotIn(":", self.qb.posts_to("customer")[0][1]["DisplayName"])
        self.assertTrue(self.fresh().qbo_id)

    def test_missing_item_is_reported_by_name_and_nothing_is_made_twice(self):
        self.qb.items = [self.qb.items[1]]
        r = qi.push(self.sent())
        self.assertFalse(r["ok"])
        self.assertIn('"Services"', r["message"])
        self.assertEqual(self.fresh().qbo_error, r["message"])
        self.assertEqual(self.fresh().qbo_id, "")
        self.qb.items.append({"Id": "I1", "Name": "Services", "Active": True})
        self.assertTrue(qi.push(self.fresh())["ok"])
        self.assertEqual(len(self.qb.posts_to("customer")), 2)                   # customer and job made once, not again on the retry
        self.assertEqual(self.fresh().qbo_error, "")

    def test_a_different_item_name_from_settings_is_used(self):
        self.qb.items.append({"Id": "I9", "Name": "Roofing work", "Active": True})
        self.setting(item_name="Roofing work")
        qi.push(self.sent())
        self.assertEqual({ln["SalesItemLineItemDetail"]["ItemRef"]["value"] for ln in self.qb.posts_to("invoice")[0][1]["Line"][:2]}, {"I9"})

    def test_no_tax_means_no_tax_line(self):
        self.inv.tax_rate = Decimal("0")
        self.inv.save()
        qi.push(self.sent())
        self.assertEqual(len(self.qb.posts_to("invoice")[0][1]["Line"]), 2)

    def test_odd_quantities_still_add_up(self):
        InvoiceLine.objects.create(invoice=self.inv, description="Odd", quantity=Decimal("0.333"), unit_price_cents=100)
        inv = self.sent()
        qi.push(inv)
        lines = self.qb.posts_to("invoice")[0][1]["Line"]
        self.assertAlmostEqual(sum(ln["Amount"] for ln in lines), inv.total_cents / 100)
        odd = lines[2]["SalesItemLineItemDetail"]
        self.assertAlmostEqual(odd["Qty"] * odd["UnitPrice"], lines[2]["Amount"], places=2)

    def test_pay_link_failure_still_leaves_the_invoice_in_quickbooks(self):
        self.qb.give_link = False
        qi.push(self.sent())
        self.assertEqual(self.fresh().qbo_pay_url, "")
        self.assertTrue(self.fresh().qbo_id)

    def test_company_that_refuses_online_payment_switches_still_gets_the_invoice(self):
        self.qb.reject_online = True
        r = qi.push(self.sent())
        self.assertTrue(r["ok"], r)
        self.assertNotIn("AllowOnlineCreditCardPayment", self.qb.posts_to("invoice")[-1][1])

    def test_online_paying_off_sends_no_switches_and_fetches_no_link(self):
        self.setting(online_pay=False)
        qi.push(self.sent())
        self.assertNotIn("AllowOnlineCreditCardPayment", self.qb.posts_to("invoice")[0][1])
        self.assertEqual(self.fresh().qbo_pay_url, "")
        self.assertFalse([r for r in self.qb.requests if r[2].get("include")])

    def test_a_draft_is_not_sent_and_nothing_happens_when_switched_off(self):
        self.assertEqual(qi.push(self.inv)["action"], "skipped")
        self.setting(push_invoices=False)
        self.assertEqual(qi.push(self.sent())["action"], "skipped")
        self.assertEqual(self.qb.posts, [])

    def test_never_runs_on_the_demo_site(self):
        with override_settings(DEMO_MODE=True):
            self.assertFalse(qi.ready())
            self.assertEqual(qi.push(self.sent())["action"], "skipped")
            self.assertFalse(qi.status(self.inv)["show"])
        self.assertEqual(self.qb.posts, [])


class UpdateAndVoidTests(QbInvoiceBase):
    def setUp(self):
        super().setUp()
        qi.push(self.sent())
        self.qb.posts.clear()

    def test_an_unchanged_invoice_is_not_sent_again(self):
        r = qi.push(self.fresh())
        self.assertEqual(r["action"], "unchanged")
        self.assertEqual(self.qb.posts, [])

    def test_a_changed_invoice_updates_the_same_quickbooks_invoice(self):
        InvoiceLine.objects.create(invoice=self.inv, description="Ridge vent", quantity=1, unit_price_cents=5000)
        self.assertEqual(qi.status(self.fresh())["state"], "stale")
        r = qi.push(self.fresh())
        self.assertEqual(r["action"], "updated")
        body = self.qb.posts_to("invoice")[0][1]
        self.assertEqual((body["Id"], body["SyncToken"], body["sparse"]), (self.fresh().qbo_id, "0", True))
        self.assertEqual(len(body["Line"]), 4)
        self.assertEqual(self.fresh().qbo_sync_token, "1")
        self.assertEqual(qi.status(self.fresh())["state"], "ok")
        self.assertEqual(len(self.qb.invoices), 1)

    def test_a_stale_sync_token_is_refreshed_and_retried(self):
        self.qb.invoices[self.fresh().qbo_id]["SyncToken"] = "5"                  # someone edited it in QuickBooks
        InvoiceLine.objects.create(invoice=self.inv, description="Ridge vent", quantity=1, unit_price_cents=5000)
        self.assertTrue(qi.push(self.fresh())["ok"])
        self.assertEqual(self.fresh().qbo_sync_token, "6")

    def test_forcing_resends_even_if_unchanged(self):
        self.assertEqual(qi.push(self.fresh(), force=True)["action"], "updated")

    def test_a_customer_deleted_in_quickbooks_is_found_or_made_again(self):
        self.qb.customers.clear()
        self.qb.invoices.clear()
        self.qb.seen.clear()
        inv = self.fresh()
        inv.qbo_id = ""
        inv.save()
        r = qi.push(self.fresh(), force=True)
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(self.qb.posts_to("customer")), 2)

    def test_voiding_voids_it_in_quickbooks_and_is_safe_to_repeat(self):
        Invoice.objects.filter(pk=self.inv.pk).update(status="void")
        r = qi.push(self.fresh())
        self.assertEqual(r["action"], "voided")
        self.assertTrue(self.qb.invoices[self.fresh().qbo_id]["Voided"])
        self.assertEqual(self.fresh().qbo_pay_url, "")
        self.assertEqual(qi.void(self.fresh())["action"], "unchanged")
        self.assertEqual(qi.status(self.fresh())["state"], "void")

    def test_voiding_something_never_sent_does_nothing(self):
        Invoice.objects.filter(pk=self.inv.pk).update(qbo_id="")
        self.assertEqual(qi.void(self.fresh())["action"], "skipped")


class WhenSentTests(QbInvoiceBase):
    def test_making_the_link_live_sends_it_to_quickbooks(self):
        self.client.post(reverse("invoice_share", args=[self.inv.pk]), {"action": "live"})
        inv = self.fresh()
        self.assertEqual(inv.status, "sent")
        self.assertTrue(inv.qbo_id)

    def test_emailing_the_link_sends_it_to_quickbooks(self):
        from .common import LOCMEM
        with override_settings(**LOCMEM):
            self.client.post(reverse("invoice_email_link", args=[self.inv.pk]), {"to": "pat@example.com", "subject": "s", "message": "m"})
        self.assertTrue(self.fresh().qbo_id)

    def test_quickbooks_down_never_stops_the_customer_link(self):
        self.qb.down = True
        r = self.client.post(reverse("invoice_share", args=[self.inv.pk]), {"action": "live"}, follow=True)
        inv = self.fresh()
        self.assertEqual((inv.status, bool(inv.share_token), inv.qbo_id), ("sent", True, ""))
        self.assertTrue(inv.qbo_error)
        self.assertContains(r, "not in QuickBooks yet")
        self.assertEqual(self.client.get(reverse("invoice_public", args=[inv.share_token]), **BROWSER).status_code, 200)

    def test_an_unexpected_crash_in_the_sender_never_reaches_the_customer(self):
        with mock.patch.object(qi, "_send", side_effect=RuntimeError("boom")):
            ish.make_live(self.inv)
        inv = self.fresh()
        self.assertEqual(inv.status, "sent")
        self.assertIn("Unexpected", inv.qbo_error)

    def test_sending_again_later_does_not_resend_what_is_already_there(self):
        ish.make_live(self.inv)
        n = len(self.qb.posts)
        ish.make_live(self.fresh())
        self.assertEqual(len(self.qb.posts), n)

    def test_switched_off_means_nothing_goes_over(self):
        self.setting(push_invoices=False)
        ish.make_live(self.inv)
        self.assertEqual(self.qb.posts, [])

    def test_the_retry_button_sends_it_and_clears_the_error(self):
        self.qb.down = True
        ish.make_live(self.inv)
        self.assertTrue(self.fresh().qbo_error)
        self.qb.down = False
        r = self.client.post(reverse("invoice_qbo", args=[self.inv.pk]), {"action": "send"}, follow=True)
        self.assertContains(r, "created in QuickBooks")
        self.assertEqual((self.fresh().qbo_error, bool(self.fresh().qbo_id)), ("", True))


class OfficePageTests(QbInvoiceBase):
    def page(self):
        return self.client.get(reverse("invoice_print", args=[self.inv.pk]))

    def test_status_line_follows_the_invoice(self):
        self.assertContains(self.page(), "goes to QuickBooks when you send it")
        self.sent()
        self.assertContains(self.page(), "Not in QuickBooks yet")
        self.assertContains(self.page(), "Send to QuickBooks")
        qi.push(self.fresh())
        r = self.page()
        self.assertContains(r, "In QuickBooks, up to date")
        self.assertContains(r, "Customers can pay online")
        InvoiceLine.objects.create(invoice=self.inv, description="More", quantity=1, unit_price_cents=100)
        r = self.page()
        self.assertContains(r, "Update in QuickBooks")

    def test_panel_hidden_when_invoices_do_not_go_to_quickbooks(self):
        self.setting(push_invoices=False)
        self.assertNotContains(self.page(), 'id="invoice-qbo"')

    def test_error_text_is_shown(self):
        self.qb.items = []
        self.sent()
        qi.push(self.fresh())
        self.assertContains(self.page(), "QuickBooks has no item named")

    def test_people_without_invoice_edit_rights_get_no_buttons(self):
        self.client.force_login(self.laborer)
        r = self.client.post(reverse("invoice_qbo", args=[self.inv.pk]), {"action": "send"})
        self.assertIn(r.status_code, (302, 403))
        self.assertEqual(self.qb.posts, [])

    def test_void_button_appears_for_a_void_invoice_still_open_in_quickbooks(self):
        qi.push(self.sent())
        Invoice.objects.filter(pk=self.inv.pk).update(status="void")
        self.assertContains(self.page(), 'value="void"')
        self.client.post(reverse("invoice_qbo", args=[self.inv.pk]), {"action": "void"})
        self.assertNotContains(self.page(), 'value="void"')

    def test_unknown_button_is_refused_kindly(self):
        r = self.client.post(reverse("invoice_qbo", args=[self.inv.pk]), {"action": "x"}, follow=True)
        self.assertContains(r, "not understood")

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(reverse("invoice_qbo", args=[self.inv.pk])).status_code, 405)


class CustomerPageTests(QbInvoiceBase):
    def public(self):
        inv = self.fresh()
        return self.client_class().get(reverse("invoice_public", args=[inv.share_token]), **BROWSER)

    def test_pay_button_links_to_quickbooks_when_it_has_a_page(self):
        ish.make_live(self.inv)
        r = self.public()
        self.assertContains(r, 'id="inv-pay-qbo"')
        self.assertContains(r, f"https://connect.intuit.com/portal/pay/{self.fresh().qbo_id}")
        self.assertNotContains(r, 'id="inv-howto"')

    def test_how_to_pay_by_phone_shows_when_there_is_no_payment_page(self):
        self.qb.give_link = False
        ish.make_live(self.inv)
        r = self.public()
        self.assertNotContains(r, 'id="inv-pay-qbo"')
        self.assertContains(r, 'id="inv-howto"')

    def test_turning_online_pay_off_hides_the_button_at_once(self):
        ish.make_live(self.inv)
        self.setting(online_pay=False)
        self.assertNotContains(self.public(), 'id="inv-pay-qbo"')

    def test_a_paid_invoice_shows_paid_not_pay(self):
        from ..models import Payment
        ish.make_live(self.inv)
        Payment.objects.create(invoice=self.inv, method="check", amount_cents=self.fresh().total_cents, received_at=date(2026, 8, 1))
        r = self.public()
        self.assertContains(r, "Paid in full")
        self.assertNotContains(r, 'id="inv-pay-qbo"')

    def test_nothing_internal_leaks_to_the_customer(self):
        ish.make_live(self.inv)
        r = self.public()
        for secret in ("Roofing 2026", "Hayes, Pat", "SyncToken", "QuickBooks"):
            self.assertNotContains(r, secret, msg_prefix=secret)

    def test_the_pretend_pay_button_still_only_exists_on_the_demo(self):
        ish.make_live(self.inv)
        self.assertNotContains(self.public(), 'name="action" value="pay"')


class SettingsTests(QbInvoiceBase):
    def test_owner_saves_settings(self):
        r = self.client.post(reverse("qbo_invoice_settings"), {"item_name": "  Roof   work ", "tax_item_name": "", "job_label": "Re-roof"}, follow=True)
        from ..models import QboConnection
        c = QboConnection.current()
        self.assertEqual((c.push_invoices, c.online_pay, c.item_name, c.tax_item_name, c.job_label), (False, False, "Roof work", "Sales tax", "Re-roof"))
        self.assertContains(r, "are not being sent")
        self.client.post(reverse("qbo_invoice_settings"), {"push_invoices": "1", "online_pay": "1"})
        c = QboConnection.current()
        self.assertEqual((c.push_invoices, c.online_pay, c.item_name, c.job_label), (True, True, "Services", "Roofing"))

    def test_only_owners_may_change_them(self):
        self.client.force_login(self.laborer)
        self.assertIn(self.client.post(reverse("qbo_invoice_settings"), {"push_invoices": "1"}).status_code, (302, 403))
        from ..models import QboConnection
        self.assertTrue(QboConnection.current().push_invoices)             # unchanged: it was already on in setUp, and the form tried to keep it on
        self.client.post(reverse("qbo_invoice_settings"), {"item_name": "Hacked"})
        self.assertEqual(QboConnection.current().item_name, "Services")

    def test_the_form_shows_on_the_connection_page_only_when_connected(self):
        self.assertContains(self.client.get(reverse("qbo_connection")), "qbo-invoice-settings")
        self.setting(status="disconnected")
        self.assertNotContains(self.client.get(reverse("qbo_connection")), "qbo-invoice-settings")

    def test_wording_no_longer_says_read_only(self):
        r = self.client.get(reverse("qbo_connection"))
        self.assertNotContains(r, "Never writes to QuickBooks")
        self.assertNotContains(r, "Topside only reads")
        self.assertContains(r, "never deletes anything")
        self.assertContains(self.client.get("/privacy/"), "creates in QuickBooks the invoices")


class ApiPostTests(QbInvoiceBase):
    def test_post_sends_json_and_the_request_id(self):
        self.api.post("customer", {"DisplayName": "X"}, request_id="abc")
        method, path, q = self.qb.requests[-1]
        self.assertEqual((method, path, q["requestid"], q["minorversion"]), ("POST", "customer", "abc", self.api.MINOR_VERSION))

    def test_a_refused_post_is_reported_not_retried(self):
        with mock.patch.object(self.api, "_http", return_value=fault(400, "Duplicate Name Exists Error", "The name supplied already exists")) as h:
            with self.assertRaises(self.api.QboError) as ctx:
                self.api.post("customer", {"DisplayName": "X"})
        self.assertEqual(h.call_count, 1)
        self.assertIn("Duplicate Name", str(ctx.exception))
