"""Tests: the customer's private invoice link (r102)."""
# ruff: noqa
from decimal import Decimal

from .common import (
    BROWSER,
    Communication,
    EstimateBase,
    Invoice,
    InvoiceLine,
    LOCMEM,
    Payment,
    TestCase,
    _mail,
    get_user_model,
    mock,
    override_settings,
    reverse,
    timezone,
)
from .. import invoice_share as ish
from ..models import Employee


class InvoiceLinkBase(EstimateBase):
    def setUp(self):
        super().setUp()
        self.inv = Invoice.objects.create(job=self.job, kind="final", status="sent", sent_at=timezone.now(), tax_rate=Decimal("0.1"))
        InvoiceLine.objects.create(invoice=self.inv, description="Full re-roof", quantity=1, unit_price_cents=100000)
        self.anon = self.client_class()

    @property
    def url(self):
        return reverse("invoice_public", args=[ish.ensure_token(Invoice.objects.get(pk=self.inv.pk))])

    def get(self, url=None, **kw):
        return self.anon.get(url or self.url, **{**BROWSER, **kw})

    def print_page(self):
        return self.client.get(reverse("invoice_print", args=[self.inv.pk]))


class InvoiceLinkTests(InvoiceLinkBase):
    def test_customer_sees_the_invoice_and_what_is_owed(self):
        r = self.get()
        self.assertEqual(r.status_code, 200)
        for text in ("Acme Roofing", "Pat Customer", "12 Oak St", "Full re-roof", "$1,000.00", "$1,100.00", "Balance due", "INV-"):
            self.assertContains(r, text)
        self.assertIn("no-store", r["Cache-Control"])
        self.assertIn("noindex", r["X-Robots-Tag"])

    def test_cost_never_appears(self):
        from ..models import Job
        Job.objects.filter(pk=self.job.pk).update(qbo_cost_cents=345678, contract_total_cents=900000)
        r = self.get()
        for secret in ("3,456", "345678", "Margin", "9,000"):
            self.assertNotContains(r, secret, msg_prefix=secret)

    def test_no_login_needed_and_unknown_tokens_get_a_404(self):
        self.assertEqual(self.get().status_code, 200)
        r = self.get(reverse("invoice_public", args=["nope"]))
        self.assertEqual(r.status_code, 404)
        self.assertContains(r, "isn't available", status_code=404)
        self.assertEqual(self.get(reverse("invoice_public", args=["x" * 70])).status_code, 404)

    def test_a_draft_or_void_invoice_has_no_working_link(self):
        url = self.url
        Invoice.objects.filter(pk=self.inv.pk).update(status="draft")
        self.assertEqual(self.get(url).status_code, 404)
        Invoice.objects.filter(pk=self.inv.pk).update(status="void")
        self.assertEqual(self.get(url).status_code, 404)

    def test_a_paid_invoice_shows_paid_and_no_pay_options(self):
        Payment.objects.create(invoice=self.inv, method="check", amount_cents=110000, received_at=timezone.localdate())
        r = self.get()
        self.assertContains(r, "Paid in full")
        self.assertContains(r, "PAID")
        self.assertNotContains(r, "How to pay")

    def test_part_paid_shows_payments_and_the_balance_left(self):
        Payment.objects.create(invoice=self.inv, method="check", amount_cents=40000, received_at=timezone.localdate())
        r = self.get()
        self.assertContains(r, "Payments received")
        self.assertContains(r, "$700.00")

    def test_live_site_shows_how_to_pay_not_a_pay_button(self):
        r = self.get()
        self.assertContains(r, "How to pay")
        self.assertContains(r, "501-555-0199")
        self.assertNotContains(r, 'value="pay"')

    def test_posting_pay_on_the_live_site_does_nothing(self):
        url = self.url
        r = self.anon.post(url, {"action": "pay"}, follow=True, **BROWSER)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Payment.objects.filter(invoice=self.inv).count(), 0)

    def test_views_are_counted_for_customers_but_not_staff_or_robots(self):
        url = self.url
        self.client.get(url, **BROWSER)                                   # staff
        self.anon.get(url, HTTP_USER_AGENT="Googlebot/2.1")                # robot
        self.anon.get(url)                                                 # no agent
        self.assertEqual(Invoice.objects.get(pk=self.inv.pk).view_count, 0)
        self.get(url)
        self.get(url)
        inv = Invoice.objects.get(pk=self.inv.pk)
        self.assertEqual(inv.view_count, 2)
        self.assertIsNotNone(inv.first_viewed_at)
        self.assertIn("Opened 2 times", ish.summary(inv)["text"])

    def test_replacing_the_link_turns_the_old_one_off(self):
        old = self.url
        r = self.client.post(reverse("invoice_share", args=[self.inv.pk]), {"action": "new"}, follow=True)
        self.assertContains(r, "New link made")
        self.assertEqual(self.get(old).status_code, 404)
        self.assertEqual(self.get().status_code, 200)

    def test_the_token_is_long_and_unique_per_invoice(self):
        other = Invoice.objects.create(job=self.job, status="sent", sent_at=timezone.now())
        a, b = ish.ensure_token(self.inv), ish.ensure_token(other)
        self.assertNotEqual(a, b)
        self.assertGreaterEqual(len(a), 40)
        self.assertEqual(ish.ensure_token(Invoice.objects.get(pk=self.inv.pk)), a)

    def test_the_secret_stays_out_of_the_change_history(self):
        from .. import changelog
        self.assertIn("share_token", changelog.TRACKED["invoice"][1])


class InvoiceOfficeTests(InvoiceLinkBase):
    def test_print_page_offers_the_link_tools(self):
        r = self.print_page()
        self.assertContains(r, 'id="invoice-link"')
        self.assertContains(r, "Make link live")
        self.assertContains(r, "Email the link to the customer")

    def test_make_live_marks_a_draft_sent_and_shows_the_link(self):
        Invoice.objects.filter(pk=self.inv.pk).update(status="draft", sent_at=None)
        r = self.client.post(reverse("invoice_share", args=[self.inv.pk]), {"action": "live"}, follow=True)
        self.assertContains(r, "The customer link is live. The invoice is now marked Sent.")
        inv = Invoice.objects.get(pk=self.inv.pk)
        self.assertEqual(inv.status, "sent")
        self.assertIsNotNone(inv.sent_at)
        self.assertContains(r, f"/i/{inv.share_token}/")
        self.assertContains(r, "Copy link")
        self.assertEqual(self.get(reverse("invoice_public", args=[inv.share_token])).status_code, 200)

    def test_a_void_invoice_cannot_be_given_a_link(self):
        Invoice.objects.filter(pk=self.inv.pk).update(status="void")
        r = self.client.post(reverse("invoice_share", args=[self.inv.pk]), {"action": "live"}, follow=True)
        self.assertContains(r, "void")
        r = self.client.post(reverse("invoice_share", args=[self.inv.pk]), {"action": "new"}, follow=True)
        self.assertContains(r, "void")
        self.assertNotContains(self.print_page(), 'id="invoice-link"')

    def test_only_people_who_can_change_invoices_get_the_buttons(self):
        for url, data in ((reverse("invoice_share", args=[self.inv.pk]), {"action": "live"}),
                          (reverse("invoice_email_link", args=[self.inv.pk]), {"to": "a@b.co"})):
            self.client.force_login(self.laborer)
            self.assertIn(self.client.post(url, data).status_code, (302, 403))
            self.assertEqual(Invoice.objects.get(pk=self.inv.pk).share_token, None)
        r = self.client.get(reverse("invoice_print", args=[self.inv.pk]))
        self.assertIn(r.status_code, (302, 403))

    def test_get_is_not_allowed_on_the_action_urls(self):
        self.assertEqual(self.client.get(reverse("invoice_share", args=[self.inv.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse("invoice_email_link", args=[self.inv.pk])).status_code, 405)

    def test_changes_are_written_to_the_history(self):
        self.client.post(reverse("invoice_share", args=[self.inv.pk]), {"action": "live"})
        from django.contrib.admin.models import LogEntry
        self.assertTrue(LogEntry.objects.filter(object_id=str(self.inv.pk), change_message__contains="Customer link made live").exists())


@override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test")
class InvoiceEmailTests(InvoiceLinkBase):
    def send(self, **kw):
        data = {"to": "pat@example.com", "subject": "", "message": "Hi Pat"}
        data.update(kw)
        return self.client.post(reverse("invoice_email_link", args=[self.inv.pk]), data, follow=True)

    def test_email_carries_the_link_and_the_balance_and_is_saved_on_the_job(self):
        r = self.send()
        self.assertContains(r, "Emailed to pat@example.com")
        m = _mail.outbox[-1]
        link = f"/i/{Invoice.objects.get(pk=self.inv.pk).share_token}/"
        self.assertEqual(m.to, ["pat@example.com"])
        self.assertIn(link, m.body)
        self.assertIn(link, m.alternatives[0].content)
        self.assertIn("$1,100.00", m.body)
        self.assertIn("View your invoice online", m.alternatives[0].content)
        self.assertEqual(m.subject, "Your invoice from Acme Roofing")
        self.assertTrue(Communication.objects.filter(job=self.job, direction="out", body__contains="Emailed the link to invoice").exists())

    def test_emailing_a_draft_makes_it_sent_and_turns_the_link_on(self):
        Invoice.objects.filter(pk=self.inv.pk).update(status="draft", sent_at=None)
        self.send()
        inv = Invoice.objects.get(pk=self.inv.pk)
        self.assertEqual(inv.status, "sent")
        self.assertEqual(self.get(reverse("invoice_public", args=[inv.share_token])).status_code, 200)

    def test_a_failed_email_changes_nothing(self):
        Invoice.objects.filter(pk=self.inv.pk).update(status="draft", sent_at=None)
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("down")):
            r = self.send()
        self.assertContains(r, "could not be sent")
        inv = Invoice.objects.get(pk=self.inv.pk)
        self.assertEqual((inv.status, inv.sent_at), ("draft", None))
        self.assertFalse(Communication.objects.filter(body__contains="Emailed the link").exists())

    def test_a_bad_address_is_refused(self):
        r = self.send(to="not an email")
        self.assertContains(r, "look like an email address")
        self.assertEqual(len(_mail.outbox), 0)

    def test_a_void_invoice_is_refused(self):
        Invoice.objects.filter(pk=self.inv.pk).update(status="void")
        self.assertContains(self.send(), "void")
        self.assertEqual(len(_mail.outbox), 0)

    @override_settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}})
    def test_without_mail_set_up_the_panel_says_so(self):
        self.assertContains(self.print_page(), "Email isn't set up yet")
        self.assertContains(self.send(), "Email is not set up yet")


@override_settings(DEMO_MODE=True)
class InvoiceDemoPayTests(InvoiceLinkBase):
    def test_the_demo_shows_a_pretend_pay_button_that_records_a_payment(self):
        r = self.get()
        self.assertContains(r, "Pay $1,100.00 now")
        self.assertContains(r, "pretend payment")
        r = self.anon.post(self.url, {"action": "pay"}, follow=True, **BROWSER)
        self.assertContains(r, "Your payment was received")
        self.assertContains(r, "Paid in full")
        p = Payment.objects.get(invoice=self.inv)
        self.assertEqual((p.method, p.amount_cents), ("card", 110000))
        self.assertIn("Demo", p.reference)
        self.assertEqual(Invoice.objects.get(pk=self.inv.pk).balance_cents, 0)

    def test_paying_twice_is_refused_and_never_double_records(self):
        self.anon.post(self.url, {"action": "pay"}, **BROWSER)
        r = self.anon.post(self.url, {"action": "pay"}, follow=True, **BROWSER)
        self.assertContains(r, "already paid")
        self.assertEqual(Payment.objects.filter(invoice=self.inv).count(), 1)

    def test_demo_pay_only_pays_what_is_still_owed(self):
        Payment.objects.create(invoice=self.inv, method="check", amount_cents=40000, received_at=timezone.localdate())
        self.assertContains(self.get(), "Pay $700.00 now")
        self.anon.post(self.url, {"action": "pay"}, **BROWSER)
        self.assertEqual(Invoice.objects.get(pk=self.inv.pk).balance_cents, 0)

    def test_the_payment_is_attributed_to_the_customer_link(self):
        from ..models import ChangeLog
        self.anon.post(self.url, {"action": "pay"}, **BROWSER)
        self.assertTrue(ChangeLog.objects.filter(model="payment", who="Customer (online link)").exists())
