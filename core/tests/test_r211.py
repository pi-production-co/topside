"""Tests: the read-only API."""
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from .. import api
from ..models import ApiKey, Estimate, EstimateLine, Invoice, InvoiceLine, Payment, ScheduleEntry
from .common import DashboardBase


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        self.j = self.job("estimate", name="Pat Hayes", address="12 Oak St")
        self.e = Estimate.objects.create(job=self.j, version=1, status="sent", sent_at=timezone.now())
        EstimateLine.objects.create(estimate=self.e, description="Roof", quantity=1, unit_price_cents=500000)
        self.inv = Invoice.objects.create(job=self.j, status="sent", due_date=date.today())
        InvoiceLine.objects.create(invoice=self.inv, description="Roof", quantity=1, unit_price_cents=500000)
        Payment.objects.create(invoice=self.inv, method="check", amount_cents=200000, received_at=date.today())
        s = timezone.now() + timedelta(days=1)
        ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=s, ends_at=s + timedelta(hours=8))
        self.row, self.key = api.make_key("Sheet", ["jobs", "customers", "estimates", "invoices", "schedule"], self.boss)

    def get(self, path, key=None, **q):
        h = {"HTTP_AUTHORIZATION": f"Bearer {key or self.key}"} if key != "" else {}
        return self.client.get("/api/v1/" + path, q, **h)


class AccessTests(Base):
    def test_no_key_or_bad_key_is_401_and_nothing_leaks(self):
        self.client.logout()
        for h in ({}, {"HTTP_AUTHORIZATION": "Bearer tsk_nope"}, {"HTTP_AUTHORIZATION": "Basic abc"}, {"HTTP_AUTHORIZATION": "Bearer notours"}):
            r = self.client.get("/api/v1/jobs/", **h)
            self.assertEqual(r.status_code, 401)
            self.assertNotIn("Pat", r.content.decode())

    def test_the_key_is_stored_hashed_and_shown_once(self):
        self.assertNotIn(self.key, [self.row.key_hash, self.row.prefix])
        self.assertTrue(self.key.startswith(self.row.prefix))
        self.assertEqual(len(self.row.key_hash), 64)
        self.assertEqual(self.get("").status_code, 200)

    def test_a_key_in_the_address_does_not_work(self):
        self.client.logout()
        self.assertEqual(self.client.get("/api/v1/jobs/", {"key": self.key}).status_code, 401)

    def test_turned_off_key_stops_working(self):
        ApiKey.objects.update(active=False)
        self.assertEqual(self.get("jobs/").status_code, 401)

    def test_scopes_are_enforced(self):
        _, k = api.make_key("Jobs only", ["jobs"])
        self.assertEqual(self.get("jobs/", k).status_code, 200)
        self.assertEqual(self.get("invoices/", k).status_code, 403)
        self.assertEqual(self.get("customers/", k).status_code, 403)
        self.assertEqual(self.get("nothing/", k).status_code, 404)
        self.assertEqual(self.get("", k).json()["may_read"], ["jobs"])

    def test_read_only(self):
        for verb in ("post", "put", "patch", "delete"):
            self.assertEqual(getattr(self.client, verb)("/api/v1/jobs/", HTTP_AUTHORIZATION=f"Bearer {self.key}").status_code, 405)
        self.assertEqual(Estimate.objects.count(), 1)

    def test_rate_limit_then_recovers(self):
        ApiKey.objects.update(window_start=timezone.now(), window_count=api.RATE)
        r = self.get("jobs/")
        self.assertEqual(r.status_code, 429)
        self.assertGreaterEqual(int(r["Retry-After"]), 1)
        ApiKey.objects.update(window_start=timezone.now() - timedelta(minutes=2))
        self.assertEqual(self.get("jobs/").status_code, 200)

    def test_key_needs_a_name_and_a_scope(self):
        with self.assertRaises(ValueError):
            api.make_key("", ["jobs"])
        with self.assertRaises(ValueError):
            api.make_key("x", ["bogus"])


class DataTests(Base):
    def test_each_resource_lists_with_expected_fields(self):
        j = self.get("jobs/").json()["data"][0]
        self.assertEqual((j["address"], j["stage"]), ("12 Oak St", self.j.stage.label))
        self.assertEqual(self.get("customers/").json()["data"][0]["name"], self.j.primary_contact.name)
        e = self.get("estimates/").json()["data"][0]
        self.assertEqual((e["status"], e["total_cents"]), ("sent", 500000))
        i = self.get("invoices/").json()["data"][0]
        self.assertEqual((i["total_cents"], i["paid_cents"], i["balance_cents"]), (500000, 200000, 300000))
        v = self.get("schedule/").json()["data"][0]
        self.assertEqual((v["kind"], v["customer"]), ("install", self.j.primary_contact.name))

    def test_detail_and_missing(self):
        self.assertEqual(self.get(f"jobs/{self.j.pk}/").json()["data"]["id"], self.j.pk)
        self.assertEqual(self.get("jobs/999999/").status_code, 404)

    def test_no_internal_secrets_in_the_output(self):
        self.e.share_token = "SECRETTOKEN"
        self.e.save()
        text = "".join(self.get(p).content.decode() for p in ("jobs/", "estimates/", "invoices/", "customers/", "schedule/"))
        for bad in ("SECRETTOKEN", "share_token", "qbo", "portal_token", "timeline_token", "sms_consent"):
            self.assertNotIn(bad, text)

    def test_paging_and_updated_since(self):
        for n in range(4):
            self.job("estimate", name=f"P{n}", address=f"{n} A St")
        first = self.get("jobs/", limit=2).json()
        self.assertEqual(len(first["data"]), 2)
        nxt = self.get("jobs/", limit=2, after=first["next_after"]).json()
        self.assertEqual(len(nxt["data"]), 2)
        self.assertNotEqual({r["id"] for r in first["data"]}, {r["id"] for r in nxt["data"]})
        last = self.get("jobs/", limit=500).json()
        self.assertIsNone(last["next_after"])
        self.assertEqual(self.get("jobs/", updated_since=(date.today() + timedelta(days=2)).isoformat()).json()["data"], [])
        self.assertGreater(len(self.get("jobs/", updated_since=(date.today() - timedelta(days=2)).isoformat()).json()["data"]), 0)

    def test_bad_parameters_are_400(self):
        for q in ({"limit": "x"}, {"limit": 0}, {"limit": 501}, {"after": "z"}, {"updated_since": "yesterday"}):
            self.assertEqual(self.get("jobs/", **q).status_code, 400)

    def test_schedule_date_window(self):
        far = (date.today() + timedelta(days=30)).isoformat()
        self.assertEqual(self.get("schedule/", **{"from": far}).json()["data"], [])
        self.assertEqual(len(self.get("schedule/", **{"to": far}).json()["data"]), 1)

    def test_response_is_not_cached(self):
        self.assertIn("no-store", self.get("jobs/")["Cache-Control"])


class PageTests(Base):
    def test_page_makes_shows_once_and_turns_off(self):
        r = self.client.post(reverse("api_keys"), {"do": "create", "name": "Zap", "scopes": ["jobs", "estimates"]})
        self.assertContains(r, "tsk_")
        new = ApiKey.objects.get(name="Zap")
        self.assertEqual(new.scopes, "jobs,estimates")
        self.assertNotContains(self.client.get(reverse("api_keys")), new.key_hash)
        r = self.client.post(reverse("api_keys"), {"do": "create", "name": "", "scopes": ["jobs"]})
        self.assertContains(r, "Give the key a name")
        self.client.post(reverse("api_keys"), {"do": "revoke", "id": new.pk})
        self.assertFalse(ApiKey.objects.get(pk=new.pk).active)

    def test_only_people_who_may_add_keys(self):
        u = self.limited_user("view_job")
        self.assertEqual(self.client.get(reverse("api_keys")).status_code, 403)
        self.assertEqual(self.client.post(reverse("api_keys"), {"do": "create", "name": "x", "scopes": ["jobs"]}).status_code, 403)
        self.assertEqual(ApiKey.objects.filter(name="x").count(), 0)
