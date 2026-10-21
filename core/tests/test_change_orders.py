"""Tests: change orders (r176)."""
# ruff: noqa
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail as djmail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import change_orders as co, pay_apps, phases as ph, send_link as sl
from ..models import ChangeOrder, Communication, Job, Note, SovLine
from .common import PhotoBase

MAIL = override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")


def monday():
    d = timezone.localdate() + timedelta(days=7)
    return d - timedelta(days=d.weekday())


class Base(PhotoBase):
    def setUp(self):
        super().setUp()
        self.job = self.job1
        self.job.contract_total_cents = 1_000_000
        self.job.save()
        self.boss = get_user_model().objects.create_superuser("coboss", "b@x.com", "pw")
        self.client.force_login(self.boss)

    def make(self, title="Replace rotted decking", price=50000, qty=2, send=False, **kw):
        c = co.create(self.job, title, self.boss)
        co.save(c, title, kw.get("reason", "Found soft decking."), kw.get("tax", "0"), kw.get("days", 0), kw.get("phase"),
                co.parse_lines(["Decking sheets"], [str(qty)], [f"{price / 100:.2f}"]))
        if send:
            co.make_live(c)
        return ChangeOrder.objects.get(pk=c.pk)


class RuleTests(Base):
    def test_numbers_count_up_per_job(self):
        a, b = self.make("One"), self.make("Two")
        self.assertEqual((a.number, b.number), (1, 2))

    def test_total_includes_tax(self):
        c = self.make(tax="8.25")
        self.assertEqual(c.subtotal_cents, 100000)
        self.assertEqual(c.tax_cents, 8250)
        self.assertEqual(c.total_cents, 108250)

    def test_needs_title_and_priced_lines(self):
        with self.assertRaises(co.ChangeOrderError):
            co.create(self.job, "  ")
        c = co.create(self.job, "Empty")
        with self.assertRaises(co.ChangeOrderError):
            co.make_live(c)
        with self.assertRaises(co.ChangeOrderError):
            co.parse_lines(["x"], ["1"], ["0"])
        with self.assertRaises(co.ChangeOrderError):
            co.parse_lines([""], ["1"], ["5"])

    def test_only_drafts_are_edited(self):
        c = self.make(send=True)
        with self.assertRaises(co.ChangeOrderError):
            co.save(c, "x", "", "0", 0, None, [])
        co.reopen(c)
        co.save(c, "New title", "", "0", 0, None, co.parse_lines(["a"], ["1"], ["1.00"]))

    def test_approve_raises_contract_once(self):
        c = self.make(send=True)
        co.approve(c, "online", "Pat Smith", ip="1.2.3.4")
        self.job.refresh_from_db()
        self.assertEqual(self.job.contract_total_cents, 1_100_000)
        c.refresh_from_db()
        self.assertEqual((c.status, c.approved_total_cents, c.applied), ("approved", 100000, True))
        with self.assertRaises(co.ChangeOrderError):
            co.approve(c, "online", "Pat Smith")
        self.job.refresh_from_db()
        self.assertEqual(self.job.contract_total_cents, 1_100_000)
        self.assertTrue(Note.objects.filter(job=self.job, body__contains="Signed online").exists())

    def test_online_approval_needs_name_and_box(self):
        c = self.make(send=True)
        with self.assertRaises(co.ChangeOrderError):
            co.approve(c, "online", "", agreed=True)
        with self.assertRaises(co.ChangeOrderError):
            co.approve(c, "online", "Pat", agreed=False)

    def test_declined_cannot_be_approved_online_but_staff_can_reopen(self):
        c = self.make(send=True)
        co.decline(c, "Too much")
        c.refresh_from_db()
        with self.assertRaises(co.ChangeOrderError):
            co.approve(c, "online", "Pat")
        co.reopen(c)
        co.make_live(c)
        co.approve(c, "phone", "Pat", user=self.boss)

    def test_void_and_approved_cannot_be_voided(self):
        a = self.make("A")
        co.void(a)
        b = self.make("B", send=True)
        co.approve(b, "paper", "Pat", user=self.boss)
        with self.assertRaises(co.ChangeOrderError):
            co.void(b)
        with self.assertRaises(co.ChangeOrderError):
            co.approve(a, "phone")

    def test_adds_sov_line_when_progress_billing_is_on(self):
        pay_apps.save_setup(self.job, Decimal("10"), [{"description": "Roof", "scheduled_cents": 1_000_000}])
        c = self.make(send=True)
        co.approve(c, "phone", "Pat", user=self.boss)
        c.refresh_from_db()
        line = c.sov_line
        self.assertTrue(line.change_order)
        self.assertEqual(line.scheduled_cents, 100000)
        self.assertIn("Change order 1", line.description)

    def test_sov_lines_added_when_billing_is_set_up_later(self):
        c = self.make(send=True)
        co.approve(c, "phone", "Pat", user=self.boss)
        self.assertFalse(self.job.sov_lines.exists())
        self.job.refresh_from_db()
        self.assertEqual(co.original_contract(self.job), 1_000_000)
        items = pay_apps.suggest_items(self.job)
        self.assertEqual(sum(i["scheduled_cents"] for i in items), 1_000_000)      # change order not scaled into the originals
        pay_apps.save_setup(self.job, Decimal("10"), items)
        self.assertEqual(self.job.sov_lines.filter(change_order=True).count(), 1)
        self.assertEqual(sum(s.scheduled_cents for s in self.job.sov_lines.all()), self.job.contract_total_cents)

    def test_days_lengthen_phase_and_push_followers(self):
        a = ph.add_phase(self.job, "Install", monday(), monday() + timedelta(days=4))
        b = ph.add_phase(self.job, "Cleanup", monday() + timedelta(days=7), monday() + timedelta(days=8))
        ph.set_after(b, [a.pk])
        c = self.make(days=3, phase=a.pk, send=True)
        co.approve(c, "phone", "Pat", user=self.boss)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual(a.end_on, ph.add_workdays(monday() + timedelta(days=4), 3))
        self.assertGreaterEqual(b.start_on, ph.add_workdays(a.end_on, 1))
        self.assertIn("CO1", a.notes)

    def test_days_need_a_phase_when_job_has_phases(self):
        ph.add_phase(self.job, "Install", monday(), monday() + timedelta(days=4))
        c = co.create(self.job, "X")
        with self.assertRaises(co.ChangeOrderError):
            co.save(c, "X", "", "0", 2, None, co.parse_lines(["a"], ["1"], ["5"]))

    def test_default_tax_comes_from_accepted_estimate(self):
        from ..models import Estimate
        Estimate.objects.create(job=self.job, status="accepted", accepted_at=timezone.now(), tax_rate=Decimal("0.0825"))
        self.assertEqual(co.create(self.job, "Taxed").tax_rate, Decimal("0.0825"))


class PublicTests(Base):
    def test_draft_and_void_links_are_gone(self):
        c = self.make()
        co.ensure_token(c)
        self.assertEqual(self.client.get(reverse("change_order_public", args=[c.share_token])).status_code, 404)
        self.assertEqual(self.client.get(reverse("change_order_public", args=["nope"])).status_code, 404)

    def test_customer_sees_page_and_approves(self):
        c = self.make(send=True, days=0)
        self.client.logout()
        url = reverse("change_order_public", args=[c.share_token])
        r = self.client.get(url)
        self.assertContains(r, "Replace rotted decking")
        self.assertContains(r, "$1,000.00")
        self.assertContains(r, "$11,000.00")
        self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow")
        r = self.client.post(url, {"action": "approve", "name": "Pat Smith", "agree": "1"}, follow=True)
        self.assertContains(r, "Approved")
        self.job.refresh_from_db()
        self.assertEqual(self.job.contract_total_cents, 1_100_000)

    def test_approve_without_box_does_nothing(self):
        c = self.make(send=True)
        self.client.logout()
        r = self.client.post(reverse("change_order_public", args=[c.share_token]), {"action": "approve", "name": "Pat"}, follow=True)
        self.assertContains(r, "tick the box")
        c.refresh_from_db()
        self.assertEqual(c.status, "sent")

    def test_customer_declines(self):
        c = self.make(send=True)
        self.client.logout()
        self.client.post(reverse("change_order_public", args=[c.share_token]), {"action": "decline", "reason": "Too high"})
        c.refresh_from_db()
        self.assertEqual((c.status, c.decline_reason), ("declined", "Too high"))

    def test_old_link_stops_after_back_to_draft_and_new_link(self):
        c = self.make(send=True)
        old = c.share_token
        co.reopen(c)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("change_order_public", args=[old])).status_code, 404)
        self.client.force_login(self.boss)
        c = ChangeOrder.objects.get(pk=c.pk)
        co.make_live(c)
        self.client.post(reverse("change_order_action", args=[c.pk]), {"act": "newlink"})
        c.refresh_from_db()
        self.assertNotEqual(c.share_token, old)


class StaffPageTests(Base):
    def test_start_from_job_and_edit_and_send(self):
        r = self.client.post(reverse("change_order_new", args=[self.job.pk]), {"title": "Extra flashing"})
        c = ChangeOrder.objects.get(job=self.job)
        self.assertRedirects(r, reverse("change_order_page", args=[c.pk]))
        r = self.client.post(reverse("change_order_action", args=[c.pk]), {"act": "send", "title": "Extra flashing", "reason": "Chimney", "tax": "0", "days": "0",
                                                                          "desc": ["Flashing"], "qty": ["1"], "price": ["250.00"]}, follow=True)
        self.assertContains(r, "customer link is live")
        c.refresh_from_db()
        self.assertEqual((c.status, c.total_cents), ("sent", 25000))
        self.assertContains(self.client.get(reverse("change_order_page", args=[c.pk])), "Customer link")

    def test_record_paper_approval(self):
        c = self.make()
        r = self.client.post(reverse("change_order_action", args=[c.pk]), {"act": "approve", "how": "paper", "name": "Pat"}, follow=True)
        self.assertContains(r, "Recorded as approved")
        self.job.refresh_from_db()
        self.assertEqual(self.job.contract_total_cents, 1_100_000)

    def test_list_and_job_card(self):
        c = self.make(send=True)
        self.assertContains(self.client.get(reverse("change_orders")), c.title)
        self.assertContains(self.client.get(reverse("job_overview", args=[self.job.pk])), "Start change order")
        self.assertNotContains(self.client.get(reverse("change_orders") + "?show=approved"), c.title)

    def test_permissions(self):
        c = self.make()
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(reverse("change_orders")).status_code, 403)
        self.assertEqual(self.client.get(reverse("change_order_page", args=[c.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("change_order_action", args=[c.pk]), {"act": "approve", "how": "paper"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("change_order_new", args=[self.job.pk]), {"title": "x"}).status_code, 403)

    def test_bad_input_is_a_message(self):
        c = self.make()
        r = self.client.post(reverse("change_order_action", args=[c.pk]), {"act": "save", "title": "", "desc": ["a"], "qty": ["1"], "price": ["1"]}, follow=True)
        self.assertContains(r, "title can")


class SendTests(Base):
    def setUp(self):
        super().setUp()
        self.contact = self.job.primary_contact
        self.contact.phone, self.contact.email = "(501) 555-0142", "pat@example.com"
        self.contact.save()
        for p in (mock.patch("core.estimates.email_ready", return_value=True), mock.patch("core.sms.configured", return_value=True)):
            p.start()
            self.addCleanup(p.stop)

    @MAIL
    def test_email_makes_it_live_and_logs(self):
        c = self.make()
        t = sl.target("change_order", c.pk)
        sl.send_email(t, "pat@example.com", "", "", None)
        c.refresh_from_db()
        self.assertEqual(c.status, "sent")
        self.assertEqual(len(djmail.outbox), 1)
        self.assertIn("/o/", djmail.outbox[0].body)
        self.assertTrue(Communication.objects.filter(job=self.job, channel="email").exists())

    def test_cannot_send_empty_or_decided(self):
        t = sl.target("change_order", co.create(self.job, "Empty").pk)
        with self.assertRaises(sl.SendLinkError):
            sl.send_text(t, "5015550142", "", None)
        d = self.make(send=True)
        co.approve(d, "phone", "Pat", user=self.boss)
        with self.assertRaises(sl.SendLinkError):
            sl.send_text(sl.target("change_order", d.pk), "5015550142", "", None)

    def test_text_sent_through_shared_rules(self):
        c = self.make()
        with mock.patch("core.sms.send", return_value="SM1") as send:
            sl.send_text(sl.target("change_order", c.pk), "5015550142", "", None)
        self.assertTrue(send.called)
        self.assertIn("/o/", send.call_args[0][1])
