"""Tests: the live QuickBooks connection (r101), with Intuit's replies simulated."""
# ruff: noqa
import json
import urllib.parse
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from .common import PipelineTestBase, date, reverse


KEYS = dict(QBO_CLIENT_ID="cid-123", QBO_CLIENT_SECRET="secret-456", QBO_ENVIRONMENT="sandbox")


def reply(status=200, body=None, tid="tid-1"):
    return status, {"intuit_tid": tid}, json.dumps(body) if body is not None else ""


TOKENS = {"access_token": "ACCESS-AAA", "refresh_token": "REFRESH-RRR", "expires_in": 3600, "x_refresh_token_expires_in": 8726400}


class FakeIntuit:
    """Stands in for qbo_api._http. token_replies and api_replies are queues; the last item repeats."""
    def __init__(self, token_replies=None, api_replies=None, discovery=None):
        self.token_replies, self.api_replies, self.discovery = list(token_replies or []), list(api_replies or []), discovery
        self.calls = []

    def _next(self, queue):
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def __call__(self, method, url, headers=None, data=None, timeout=25):
        self.calls.append((method, url, headers or {}, data))
        if "openid" in url:
            if self.discovery is None:
                raise OSError("no network")
            return reply(200, self.discovery)
        if "tokens/bearer" in url:
            return self._next(self.token_replies)
        if "tokens/revoke" in url:
            return reply(200, {})
        return self._next(self.api_replies)

    def api_calls(self):
        return [c for c in self.calls if "/v3/company/" in c[1]]

    def token_forms(self):
        return [urllib.parse.parse_qs(c[3].decode()) for c in self.calls if "tokens/bearer" in c[1]]


@override_settings(**KEYS)
class QboApiTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        from .. import qbo_api
        from ..models import QboConnection
        self.api = qbo_api
        qbo_api._discovery_cache.clear()
        p = mock.patch.object(qbo_api, "_sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)
        self.conn = QboConnection.current()

    def connect(self, expires_in=timedelta(minutes=50)):
        c = self.conn
        c.realm_id, c.environment, c.status = "9130", "sandbox", "connected"
        c.access_token, c.refresh_token = self.api.encrypt("ACCESS-OLD"), self.api.encrypt("REFRESH-OLD")
        c.access_expires_at = timezone.now() + expires_in
        c.refresh_expires_at = timezone.now() + timedelta(days=90)
        c.save()

    def fake(self, **kw):
        f = FakeIntuit(**kw)
        p = mock.patch.object(self.api, "_http", f)
        p.start()
        self.addCleanup(p.stop)
        return f

    def request_with_session(self):
        from django.test import RequestFactory
        from django.contrib.sessions.backends.db import SessionStore
        r = RequestFactory().get("/admin/quickbooks/callback/")
        r.session = SessionStore()
        return r

    # ---- connecting
    def test_begin_builds_the_address_and_remembers_a_random_state(self):
        self.fake()
        r = self.request_with_session()
        url = self.api.begin(r)
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual((q["client_id"], q["response_type"], q["scope"]), (["cid-123"], ["code"], ["com.intuit.quickbooks.accounting"]))
        self.assertEqual(q["state"], [r.session["qbo_state"]])
        self.assertGreaterEqual(len(q["state"][0]), 30)
        self.assertTrue(q["redirect_uri"][0].endswith("/admin/quickbooks/callback/"))

    def test_endpoints_come_from_the_discovery_document(self):
        self.fake(discovery={"authorization_endpoint": "https://example.intuit.test/auth", "token_endpoint": "https://example.intuit.test/token"})
        self.assertEqual(self.api.endpoints()["authorization_endpoint"], "https://example.intuit.test/auth")
        self.assertTrue(self.api.endpoints()["revocation_endpoint"].startswith("https://"))        # not in the document: built-in fallback

    def test_discovery_failure_uses_built_in_addresses(self):
        self.fake(discovery=None)
        self.assertIn("appcenter.intuit.com", self.api.endpoints()["authorization_endpoint"])

    def test_callback_with_wrong_or_missing_state_is_refused_and_logged(self):
        from django.test import RequestFactory
        from ..models import QboLog, QboConnection
        self.fake(token_replies=[reply(200, TOKENS)])
        r = self.request_with_session()
        r.session["qbo_state"] = "right"
        r.GET = {"state": "wrong", "code": "c", "realmId": "9130"}
        with self.assertRaises(self.api.QboError):
            self.api.finish(r, self.boss)
        self.assertTrue(QboLog.objects.filter(what="csrf").exists())
        self.assertEqual(QboConnection.current().status, "disconnected")
        r2 = self.request_with_session()
        r2.GET = {"state": "x", "code": "c", "realmId": "9130"}
        with self.assertRaises(self.api.QboError):
            self.api.finish(r2, self.boss)

    def test_callback_stores_tokens_encrypted_and_never_in_the_log(self):
        from ..models import QboLog
        f = self.fake(token_replies=[reply(200, TOKENS)], api_replies=[reply(200, {"CompanyInfo": {"CompanyName": "Acme Roofing"}})])
        r = self.request_with_session()
        r.session["qbo_state"] = "abc"
        r.GET = {"state": "abc", "code": "the-code", "realmId": "9130"}
        conn = self.api.finish(r, self.boss)
        conn.refresh_from_db()
        self.assertEqual((conn.status, conn.realm_id, conn.company_name, conn.connected_by), ("connected", "9130", "Acme Roofing", self.boss))
        self.assertNotIn("ACCESS-AAA", conn.access_token)
        self.assertNotIn("REFRESH-RRR", conn.refresh_token)
        self.assertEqual((self.api.decrypt(conn.access_token), self.api.decrypt(conn.refresh_token)), ("ACCESS-AAA", "REFRESH-RRR"))
        self.assertNotIn("ACCESS-AAA", json.dumps(list(QboLog.objects.values()), default=str))
        self.assertEqual(f.token_forms()[0]["grant_type"], ["authorization_code"])
        self.assertTrue(f.calls[1][2]["Authorization"].startswith("Basic ") if "tokens/bearer" in f.calls[1][1] else True)

    def test_user_who_declines_connects_nothing(self):
        self.fake()
        r = self.request_with_session()
        r.session["qbo_state"] = "abc"
        r.GET = {"state": "abc", "error": "access_denied"}
        with self.assertRaises(self.api.QboError):
            self.api.finish(r, self.boss)

    # ---- tokens
    def test_expiring_access_token_is_refreshed_first_and_the_new_refresh_token_saved(self):
        self.connect(expires_in=timedelta(minutes=2))
        f = self.fake(token_replies=[reply(200, TOKENS)], api_replies=[reply(200, {"ok": 1})])
        self.assertEqual(self.api.get("companyinfo/9130"), {"ok": 1})
        self.assertEqual(f.token_forms()[0]["grant_type"], ["refresh_token"])
        self.assertEqual(f.token_forms()[0]["refresh_token"], ["REFRESH-OLD"])
        self.conn.refresh_from_db()
        self.assertEqual(self.api.decrypt(self.conn.refresh_token), "REFRESH-RRR")
        self.assertEqual(f.api_calls()[0][2]["Authorization"], "Bearer ACCESS-AAA")

    def test_fresh_token_is_not_refreshed(self):
        self.connect()
        f = self.fake(api_replies=[reply(200, {"ok": 1})])
        self.api.get("companyinfo/9130")
        self.assertEqual(f.token_forms(), [])

    def test_expired_access_token_error_refreshes_and_repeats_once(self):
        from ..models import QboLog
        self.connect()
        f = self.fake(token_replies=[reply(200, TOKENS)], api_replies=[reply(401, {"fault": 1}, "tid-401"), reply(200, {"ok": 2})])
        self.assertEqual(self.api.get("companyinfo/9130"), {"ok": 2})
        self.assertEqual(len(f.api_calls()), 2)
        self.assertEqual(len(f.token_forms()), 1)
        self.assertTrue(QboLog.objects.filter(what="expired", intuit_tid="tid-401").exists())

    def test_rejected_again_after_refresh_asks_to_reconnect(self):
        self.connect()
        self.fake(token_replies=[reply(200, TOKENS)], api_replies=[reply(401, {})])
        with self.assertRaises(self.api.QboError) as ctx:
            self.api.get("companyinfo/9130")
        self.assertTrue(ctx.exception.reconnect)
        self.conn.refresh_from_db()
        self.assertEqual((self.conn.status, self.conn.access_token, self.conn.refresh_token), ("reconnect", "", ""))

    def test_invalid_grant_and_expired_refresh_token_ask_to_reconnect_and_are_not_retried(self):
        from ..models import QboLog
        self.connect(expires_in=timedelta(seconds=10))
        f = self.fake(token_replies=[reply(400, {"error": "invalid_grant"}, "tid-grant")])
        with self.assertRaises(self.api.QboError) as ctx:
            self.api.get("companyinfo/9130")
        self.assertTrue(ctx.exception.reconnect)
        self.assertEqual(len(f.token_forms()), 1)
        self.conn.refresh_from_db()
        self.assertEqual(self.conn.status, "reconnect")
        self.assertTrue(QboLog.objects.filter(intuit_tid="tid-grant", message__contains="invalid_grant").exists())
        with self.assertRaises(self.api.QboError):                          # and it does not try again while disconnected
            self.api.get("companyinfo/9130")
        self.assertEqual(len(f.api_calls()), 0)

    # ---- errors
    def test_temporary_trouble_is_retried_then_works(self):
        self.connect()
        f = self.fake(api_replies=[reply(429, {}, "t1"), reply(503, {}, "t2"), reply(200, {"ok": 3})])
        self.assertEqual(self.api.get("companyinfo/9130"), {"ok": 3})
        self.assertEqual(len(f.api_calls()), 3)

    def test_persistent_trouble_stops_after_a_few_tries_with_a_plain_message(self):
        from ..models import QboLog
        self.connect()
        f = self.fake(api_replies=[reply(500, {}, "tid-500")])
        with self.assertRaises(self.api.QboError) as ctx:
            self.api.get("companyinfo/9130")
        self.assertEqual(len(f.api_calls()), 3)
        self.assertEqual(ctx.exception.tid, "tid-500")
        self.assertEqual(QboLog.objects.filter(intuit_tid="tid-500").count(), 3)

    def test_network_failure_is_retried(self):
        self.connect()
        calls = []
        def flaky(*a, **k):
            calls.append(1)
            if len(calls) < 3:
                raise OSError("down")
            return reply(200, {"ok": 4})
        with mock.patch.object(self.api, "_http", flaky):
            self.assertEqual(self.api.get("companyinfo/9130"), {"ok": 4})

    def test_validation_and_syntax_errors_are_explained_and_not_retried(self):
        from ..models import QboLog
        self.connect()
        body = {"Fault": {"Error": [{"Message": "Invalid query", "Detail": "QueryParserError: bad token"}], "type": "ValidationFault"}}
        f = self.fake(api_replies=[reply(400, body, "tid-400")])
        with self.assertRaises(self.api.QboError) as ctx:
            self.api.get("query", {"query": "select nonsense"})
        self.assertEqual(len(f.api_calls()), 1)
        self.assertIn("Invalid query", str(ctx.exception))
        row = QboLog.objects.get(what="validation")
        self.assertEqual((row.status, row.intuit_tid), (400, "tid-400"))

    def test_refusal_for_a_missing_feature_is_reported_not_retried(self):
        self.connect()
        f = self.fake(api_replies=[reply(403, {"Fault": {"Error": [{"Message": "Feature not supported"}]}}, "tid-403")])
        with self.assertRaises(self.api.QboError) as ctx:
            self.api.get("query", {"query": "select * from Estimate"})
        self.assertEqual(len(f.api_calls()), 1)
        self.assertIn("plan", str(ctx.exception))
        self.assertIn("Feature not supported", str(ctx.exception))

    def test_query_all_pages_until_a_short_page(self):
        self.connect()
        full = [{"Id": str(i)} for i in range(1000)]
        f = self.fake(api_replies=[reply(200, {"QueryResponse": {"Estimate": full}}), reply(200, {"QueryResponse": {"Estimate": [{"Id": "x"}]}})])
        self.assertEqual(len(self.api.query_all("Estimate", "TxnDate >= '2026-01-01'")), 1001)
        sql = urllib.parse.parse_qs(urllib.parse.urlparse(f.api_calls()[1][1]).query)["query"][0]
        self.assertIn("startposition 1001", sql)

    def test_disconnect_revokes_and_forgets(self):
        self.connect()
        f = self.fake()
        self.api.disconnect(self.conn)
        self.conn.refresh_from_db()
        self.assertEqual((self.conn.status, self.conn.access_token, self.conn.refresh_token), ("disconnected", "", ""))
        self.assertTrue(any("revoke" in c[1] for c in f.calls))

    def test_asking_while_not_connected_is_refused_without_calling_out(self):
        f = self.fake()
        with self.assertRaises(self.api.QboError):
            self.api.get("companyinfo/1")
        self.assertEqual(f.calls, [])

    def test_old_log_rows_are_cleaned_up(self):
        from ..models import QboLog
        old = QboLog.objects.create(what="x")
        QboLog.objects.filter(pk=old.pk).update(at=timezone.now() - timedelta(days=120))
        self.api.log("new")
        self.assertFalse(QboLog.objects.filter(pk=old.pk).exists())


@override_settings(**KEYS)
class QboConnectPagesTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        from .. import qbo_api
        qbo_api._discovery_cache.clear()
        self.api = qbo_api

    def two_step(self, user):
        from ..models import TwoStep
        TwoStep.objects.create(user=user, secret="JBSWY3DPEHPK3PXP", enabled=True)

    def test_only_owners_see_the_page(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_user("clerk", password="x", is_staff=True)
        u.groups.clear()
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("qbo_connection")).status_code, 403)
        self.assertEqual(self.client.post(reverse("qbo_connect")).status_code, 403)
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("qbo_connection")), "QuickBooks connection")

    def test_connect_needs_two_step_first(self):
        self.client.force_login(self.boss)
        r = self.client.post(reverse("qbo_connect"), follow=True)
        self.assertContains(r, "Turn on two-step sign-in")
        self.assertContains(self.client.get(reverse("qbo_connection")), "qbo-needs-two-step")

    def test_connect_sends_the_owner_to_intuit_and_the_callback_finishes(self):
        self.two_step(self.boss)
        self.client.force_login(self.boss)
        f = FakeIntuit(token_replies=[reply(200, TOKENS)], api_replies=[reply(200, {"CompanyInfo": {"CompanyName": "Acme"}})])
        with mock.patch.object(self.api, "_http", f):
            r = self.client.post(reverse("qbo_connect"))
            self.assertEqual(r.status_code, 302)
            self.assertIn("appcenter.intuit.com", r["Location"])
            state = urllib.parse.parse_qs(urllib.parse.urlparse(r["Location"]).query)["state"][0]
            r = self.client.get(reverse("qbo_callback"), {"state": state, "code": "c", "realmId": "9130"}, follow=True)
        self.assertContains(r, "Connected to QuickBooks (Acme)")
        self.assertContains(r, "Status: Connected")
        self.assertNotContains(r, "ACCESS-AAA")
        self.assertNotContains(r, "REFRESH-RRR")

    def test_callback_with_bad_state_shows_a_plain_message(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("qbo_callback"), {"state": "nope", "code": "c", "realmId": "1"}, follow=True)
        self.assertContains(r, "could not be verified")
        self.assertContains(self.client.get(reverse("qbo_log")), "csrf")

    def test_not_configured_says_what_to_add(self):
        self.client.force_login(self.boss)
        with override_settings(QBO_CLIENT_ID="", QBO_CLIENT_SECRET=""):
            self.assertContains(self.client.get(reverse("qbo_connection")), "qbo-not-configured")

    def test_demo_copy_never_connects(self):
        self.two_step(self.boss)
        self.client.force_login(self.boss)
        with override_settings(DEMO_MODE=True):
            r = self.client.post(reverse("qbo_connect"), follow=True)
            self.assertContains(r, "never connects to a real QuickBooks")
            self.assertEqual(self.client.get(reverse("qbo_callback"), {"state": "x"}).status_code, 403)

    def test_needs_reconnect_is_shown_with_a_button(self):
        from ..models import QboConnection
        c = QboConnection.current()
        c.status, c.last_error = "reconnect", "QuickBooks refused the saved login"
        c.save()
        self.two_step(self.boss)
        self.client.force_login(self.boss)
        r = self.client.get(reverse("qbo_connection"))
        self.assertContains(r, "qbo-needs-reconnect")
        self.assertContains(r, "Reconnect to QuickBooks")
        self.assertContains(self.client.get(reverse("qbo_import")), "qbo-pull-reconnect")

    def test_disconnect_button(self):
        from ..models import QboConnection
        c = QboConnection.current()
        c.status, c.realm_id = "connected", "9130"
        c.refresh_token = self.api.encrypt("R")
        c.save()
        self.client.force_login(self.boss)
        with mock.patch.object(self.api, "_http", FakeIntuit()):
            r = self.client.post(reverse("qbo_disconnect"), follow=True)
        self.assertContains(r, "Disconnected from QuickBooks")
        self.assertEqual(QboConnection.current().status, "disconnected")

    def test_support_contact_and_log_are_shown(self):
        from ..models import BrandSettings
        b = BrandSettings.objects.first() or BrandSettings.objects.create()
        b.company_email = "office@acme.test"
        b.save()
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("qbo_connection")), "office@acme.test")
        self.assertContains(self.client.get(reverse("qbo_log")), "QuickBooks log")


EST_DOC = {"Id": "1", "DocNumber": "44001", "TxnDate": "2026-07-16", "TotalAmt": 1512.00, "TxnStatus": "Accepted",
           "CustomerRef": {"value": "5", "name": "Hayes, Pat and Sam:Gutter 2026.07.16"},
           "Line": [{"DetailType": "SalesItemLineItemDetail", "Amount": 1400.00, "Description": "Install 120 ft gutter",
                     "SalesItemLineItemDetail": {"ItemRef": {"name": "Gutter"}, "Qty": 120, "UnitPrice": 11.6666667}},
                    {"DetailType": "SubTotalLineDetail", "Amount": 1400.00, "SubTotalLineDetail": {}}]}


@override_settings(**KEYS)
class QboPullTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        from .. import qbo_api
        from ..models import QboConnection
        self.api = qbo_api
        qbo_api._discovery_cache.clear()
        c = QboConnection.current()
        c.realm_id, c.environment, c.status = "9130", "sandbox", "connected"
        c.access_token, c.refresh_token = qbo_api.encrypt("A"), qbo_api.encrypt("R")
        c.access_expires_at = timezone.now() + timedelta(minutes=50)
        c.save()
        self.hayes = self.job("scheduled", name="Pat and Sam Hayes", address="1 Oak St")
        self.hayes.sold_at = date(2026, 7, 16)
        self.hayes.save()
        self.client.force_login(self.boss)

    def fetch(self, entity, docs):
        return mock.patch.object(self.api, "_http", FakeIntuit(api_replies=[reply(200, {"QueryResponse": {entity: docs}})]))

    def test_estimate_lines_and_tax_become_import_lines(self):
        from .. import qbo_import
        rows, skipped = qbo_import.rows_from_api([EST_DOC, {"Id": "2", "DocNumber": "", "TotalAmt": 0}], "estimates")
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["number"], r["date"], r["total"], r["txn_status"], r["customer"]), ("44001", "2026-07-16", 151200, "accepted", "Hayes, Pat and Sam:Gutter 2026.07.16"))
        self.assertEqual([(ln["text"], ln["qty"], ln["unit"]) for ln in r["lines"][:1]], [("Gutter - Install 120 ft gutter", "1", 140000)])
        self.assertEqual(r["lines"][-1], {"text": "Sales tax and adjustments", "qty": "1", "unit": 11200})
        self.assertEqual(skipped["with no amount"], 1)

    def test_pull_estimates_previews_then_imports_with_quickbooks_status_and_lines(self):
        from ..models import Estimate
        rejected = {**EST_DOC, "Id": "3", "DocNumber": "44002", "TxnDate": "2026-07-20", "TotalAmt": 900.00, "TxnStatus": "Rejected", "Line": []}
        with self.fetch("Estimate", [EST_DOC, rejected]):
            r = self.client.post(reverse("qbo_import"), {"do": "pull", "kind": "estimates", "since": "2026-01-01"})
        self.assertContains(r, "qbo-estimate-outcomes")
        self.assertContains(r, "44001")
        self.assertEqual(Estimate.objects.count(), 0)                         # nothing saved until confirmed
        r = self.client.post(reverse("qbo_import"), {"do": "import"}, follow=True)
        self.assertContains(r, "2 estimates imported (1 accepted, 1 declined")
        by = {e.source_ref: e for e in Estimate.objects.all()}
        self.assertEqual((by["44001"].status, by["44002"].status), ("accepted", "declined"))
        self.assertEqual(by["44001"].lines.count(), 2)
        self.assertEqual(by["44001"].total_cents, 151200)

    def test_pull_invoices_uses_quickbooks_balance_for_payments(self):
        from ..models import Invoice
        inv = {"Id": "9", "DocNumber": "46146", "TxnDate": "2026-07-30", "DueDate": "2026-08-30", "TotalAmt": 1000.00, "Balance": 400.00,
               "CustomerRef": {"name": "Hayes, Pat and Sam:Gutter 2026.07.16"},
               "Line": [{"DetailType": "SalesItemLineItemDetail", "Amount": 1000.00, "Description": "Gutters", "SalesItemLineItemDetail": {"Qty": 1, "UnitPrice": 1000}}]}
        with self.fetch("Invoice", [inv]):
            r = self.client.post(reverse("qbo_import"), {"do": "pull", "kind": "invoices"})
        self.assertContains(r, "From QuickBooks: each invoice")
        r = self.client.post(reverse("qbo_import"), {"do": "import", "payments": "1"}, follow=True)
        self.assertContains(r, "1 invoices with 1 lines imported")
        made = Invoice.objects.get(source_ref="46146")
        self.assertEqual(made.payments.first().amount_cents, 60000)

    def test_a_connection_problem_shows_a_message_with_the_tid_and_changes_nothing(self):
        from ..models import Estimate
        bad = FakeIntuit(api_replies=[reply(400, {"Fault": {"Error": [{"Message": "Bad query"}]}}, "tid-bad")])
        with mock.patch.object(self.api, "_http", bad):
            r = self.client.post(reverse("qbo_import"), {"do": "pull", "kind": "estimates"}, follow=True)
        self.assertContains(r, "Bad query")
        self.assertContains(r, "tid-bad")
        self.assertEqual(Estimate.objects.count(), 0)

    def test_pull_box_only_shows_when_connected(self):
        self.assertContains(self.client.get(reverse("qbo_import")), "qbo-pull")
        from ..models import QboConnection
        c = QboConnection.current()
        c.status = "disconnected"
        c.save()
        self.assertNotContains(self.client.get(reverse("qbo_import")), 'id="qbo-pull"')
