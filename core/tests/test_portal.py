"""Tests: the one customer link per job (r179)."""
# ruff: noqa
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail as djmail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import change_orders as co, estimate_share, invoice_share, portal, send_link as sl
from ..models import Communication, Estimate, EstimateLine, Invoice, InvoiceLine, Job, Payment
from .common import PhotoBase

MAIL = override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")


class Base(PhotoBase):
    def setUp(self):
        super().setUp()
        self.job = self.job1
        self.boss = get_user_model().objects.create_superuser("pboss", "b@x.com", "pw")
        self.client.force_login(self.boss)

    def estimate(self, sent=True, version=1):
        e = Estimate.objects.create(job=self.job, version=version)
        EstimateLine.objects.create(estimate=e, description="Roof", quantity=1, unit_price_cents=500000)
        if sent:
            estimate_share.make_live(e)
        return e

    def invoice(self, sent=True, paid=0):
        inv = Invoice.objects.create(job=self.job)
        InvoiceLine.objects.create(invoice=inv, description="Work", quantity=1, unit_price_cents=100000)
        if sent:
            invoice_share.make_live(inv)
        if paid:
            Payment.objects.create(invoice=inv, amount_cents=paid, method="check", received_at=timezone.localdate())
        return inv


class RuleTests(Base):
    def test_token_on_new_off(self):
        self.assertIsNone(portal.find("x"))
        t = portal.turn_on(self.job)
        self.assertEqual(portal.turn_on(self.job), t)
        self.assertEqual(portal.find(t).pk, self.job.pk)
        t2 = portal.new_token(self.job)
        self.assertNotEqual(t, t2)
        self.assertIsNone(portal.find(t))
        portal.turn_off(self.job)
        self.assertIsNone(portal.find(t2))
        self.assertEqual(portal.public_path(Job.objects.get(pk=self.job.pk)), "")

    def test_only_live_items_show(self):
        self.estimate(sent=False, version=1)
        self.invoice(sent=False)
        self.assertEqual(portal.view(self.job)["count"], 0)
        self.estimate(version=2)
        self.invoice()
        names = [n for n, _ in portal.view(self.job)["sections"]]
        self.assertEqual(names, ["Estimates", "Invoices"])

    def test_draft_and_void_change_orders_hidden(self):
        c = co.create(self.job, "Decking", self.boss)
        co.save(c, "Decking", "r", "0", 0, None, co.parse_lines(["Sheets"], ["1"], ["10.00"]))
        self.assertEqual(portal.view(self.job)["count"], 0)
        co.make_live(c)
        self.assertEqual(portal.view(self.job)["sections"][0][0], "Change orders")

    def test_invoice_balance_and_paid(self):
        self.invoice(paid=40000)
        v = portal.view(self.job)
        self.assertEqual(v["owed"], 60000)
        self.invoice(paid=100000)
        rows = dict(portal.view(self.job)["sections"])["Invoices"]
        self.assertEqual(sorted(r["word"] for r in rows), ["Balance due", "Paid in full"])

    def test_estimate_state_words(self):
        e = self.estimate()
        self.assertEqual(portal.view(self.job)["sections"][0][1][0]["word"], "Waiting for your answer")
        e.status = Estimate.Status.ACCEPTED
        e.accepted_total_cents = 500000
        e.save()
        self.assertEqual(portal.view(self.job)["sections"][0][1][0]["word"], "Accepted")

    def test_timeline_only_when_shared(self):
        from .. import timeline_share
        self.assertEqual(portal.view(self.job)["count"], 0)
        timeline_share.turn_on(self.job)
        self.assertEqual(portal.view(Job.objects.get(pk=self.job.pk))["count"], 0)    # no visible phases yet


class PublicPageTests(Base):
    def test_page_lists_items_and_links(self):
        e = self.estimate()
        self.invoice()
        t = portal.turn_on(self.job)
        self.client.logout()
        r = self.client.get(reverse("portal_public", args=[t]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Your project")
        self.assertContains(r, reverse("estimate_public", args=[Estimate.objects.get(pk=e.pk).share_token]))
        self.assertContains(r, "is still owed")
        self.assertEqual(r["Cache-Control"].split(",")[0].strip(), "no-store") if "no-store" in r["Cache-Control"] else self.fail("no-store")
        self.assertIn("noindex", r["X-Robots-Tag"])

    def test_empty_portal_friendly(self):
        t = portal.turn_on(self.job)
        self.assertContains(self.client.get(reverse("portal_public", args=[t])), "Nothing has been shared yet")

    def test_bad_and_old_tokens_404(self):
        t = portal.turn_on(self.job)
        portal.new_token(self.job)
        for tok in (t, "nope", "x" * 80):
            r = self.client.get(reverse("portal_public", args=[tok[:70]]))
            self.assertEqual(r.status_code, 404)
            self.assertContains(r, "isn't available", status_code=404)

    def test_post_not_allowed(self):
        t = portal.turn_on(self.job)
        self.assertEqual(self.client.post(reverse("portal_public", args=[t])).status_code, 405)


class StaffTests(Base):
    def test_buttons(self):
        url = reverse("portal_action", args=[self.job.pk])
        self.client.post(url, {"action": "on"})
        t = Job.objects.get(pk=self.job.pk).portal_token
        self.assertTrue(t)
        self.client.post(url, {"action": "new"})
        self.assertNotEqual(Job.objects.get(pk=self.job.pk).portal_token, t)
        self.client.post(url, {"action": "off"})
        self.assertIsNone(Job.objects.get(pk=self.job.pk).portal_token)
        self.assertEqual(self.client.post(url, {"action": "zzz"}).status_code, 404)

    def test_overview_card(self):
        r = self.client.get(reverse("job_overview", args=[self.job.pk]))
        self.assertContains(r, "Turn on the customer portal")
        portal.turn_on(self.job)
        r = self.client.get(reverse("job_overview", args=[self.job.pk]))
        self.assertContains(r, "Preview what the customer sees")
        self.assertContains(r, 'id="send-link-portal"')

    def test_needs_permission(self):
        u = get_user_model().objects.create_user("plain", "p@x.com", "pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.post(reverse("portal_action", args=[self.job.pk]), {"action": "on"}).status_code, 403)
        self.assertIsNone(Job.objects.get(pk=self.job.pk).portal_token)


@MAIL
class SendTests(Base):
    def setUp(self):
        super().setUp()
        self.job.primary_contact.email = "cust@example.com"
        self.job.primary_contact.save()

    def test_target_and_words(self):
        t = sl.target("portal", self.job.pk)
        self.assertEqual((t.kind, t.job.pk, t.label), ("portal", self.job.pk, "customer portal"))
        self.assertIn("Everything for your job", sl.default_message(t, "email"))
        self.assertIn("project page", sl.default_subject(t))
        self.assertTrue(sl._check_user("portal", self.job, self.boss))

    def test_email_makes_link_live_and_logs(self):
        with mock.patch("core.estimates.email_ready", return_value=True):
            self.client.post(reverse("send_link"), {"kind": "portal", "pk": self.job.pk, "via": "email", "to": "cust@example.com", "subject": "", "message": ""})
        self.assertEqual(len(djmail.outbox), 1)
        tok = Job.objects.get(pk=self.job.pk).portal_token
        self.assertTrue(tok)
        self.assertIn(reverse("portal_public", args=[tok]), djmail.outbox[0].body)
        self.assertTrue(Communication.objects.filter(job=self.job, body__contains="customer portal").exists())
