"""Tests: Phase A of the growth milestone: website request page, Log a call on prospects, Lead sources report."""
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import leads
from ..models import Contact, Invoice, Job, Payment, Prospect, TextSignup
from .common import PhotoBase


class FormBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("r207boss", "b@x.com", "pw")

    def send(self, **over):
        data = {"name": "Pat Jones", "phone": "(501) 555-0142", "email": "pat@example.com", "address": "12 Oak St", "city": "Conway", "zip_code": "72032",
                "need": "repair", "message": "Leak over the kitchen."}
        data.update(over)
        return self.client.post(reverse("request_estimate"), data, REMOTE_ADDR="10.0.0.7")


class RequestFormTests(FormBase):
    def test_page_is_public_and_shows_the_form(self):
        r = self.client.get(reverse("request_estimate"))
        self.assertContains(r, "Request an estimate")
        self.assertContains(r, 'name="message"')

    def test_request_makes_a_prospect_with_source_and_details(self):
        r = self.send()
        self.assertContains(r, "we got your request")
        p = Prospect.objects.get(name="Pat Jones")
        self.assertEqual((p.source, p.interest, p.status, p.city), ("Website", "repair", "new", "Conway"))
        self.assertIn("Leak over the kitchen.", p.notes)
        self.assertIn("Agreed to texts: no", p.notes)
        self.assertEqual(p.follow_up_on, timezone.localdate())
        self.assertFalse(TextSignup.objects.exists())

    def test_text_agreement_is_recorded_only_when_ticked(self):
        self.send(consent="1")
        self.assertTrue(TextSignup.objects.exists())
        self.assertIn("Agreed to texts: yes", Prospect.objects.get().notes)

    def test_needs_a_name_and_a_way_to_reach_them(self):
        self.assertContains(self.send(name=""), "enter your name")
        self.assertContains(self.send(phone="", email=""), "phone number or an email")
        self.assertContains(self.send(email="nope"), "email address doesn")
        self.assertContains(self.send(consent="1", phone=""), "mobile number")
        self.assertEqual(Prospect.objects.count(), 0)

    def test_robot_box_makes_nothing(self):
        r = self.send(website="http://spam")
        self.assertContains(r, "we got your request")
        self.assertEqual(Prospect.objects.count(), 0)

    def test_same_person_again_adds_to_the_open_prospect(self):
        self.send()
        self.send(message="Also the gutters.", phone="501-555-0142")
        self.assertEqual(Prospect.objects.count(), 1)
        self.assertIn("Also the gutters.", Prospect.objects.get().notes)

    def test_a_closed_prospect_does_not_swallow_a_new_request(self):
        self.send()
        Prospect.objects.update(status="not_a_fit")
        self.send()
        self.assertEqual(Prospect.objects.count(), 2)

    def test_rate_limit_per_connection(self):
        for i in range(leads.IP_LIMIT_PER_HOUR):
            self.send(name=f"P{i}", phone=f"(501) 555-{1000 + i}", email=f"p{i}@example.com")
        self.assertContains(self.send(name="One more"), "lot of requests")

    def test_global_limit_stops_a_flood_from_many_connections(self):
        for i in range(leads.GLOBAL_LIMIT_PER_HOUR):
            Prospect.objects.create(name=f"x{i}", source="Website")
        self.assertContains(self.send(), "lot of requests")

    def test_the_office_is_emailed(self):
        from ..models import BrandSettings
        BrandSettings.objects.update_or_create(pk=1, defaults={"company_email": "office@pi.test"})
        with mock.patch("core.estimates.email_ready", return_value=True), override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            self.send()
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("New website request: Pat Jones", mail.outbox[0].subject)
        self.assertIn("/prospect/", mail.outbox[0].body)

    def test_long_message_is_cut_and_html_is_not_run(self):
        self.send(message="<script>x</script>" + "a" * 5000)
        notes = Prospect.objects.get().notes
        self.assertLess(len(notes), 2400)
        r = self.client.get(reverse("admin:core_prospect_change", args=[Prospect.objects.get().pk])) if self.client.login(username="r207boss", password="pw") else None
        self.assertNotContains(r, "<script>x</script>")


class LogCallTests(FormBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.p = Prospect.objects.create(name="Lee", phone="5015550111")

    def post(self, **d):
        return self.client.post(reverse("prospect_log_call", args=[self.p.pk]), d, follow=True)

    def test_prospect_page_has_the_call_box(self):
        r = self.client.get(reverse("admin:core_prospect_change", args=[self.p.pk]))
        self.assertContains(r, "Log a call")
        self.assertContains(r, "Spoke with them")
        self.assertContains(r, 'formaction="%s"' % reverse("prospect_log_call", args=[self.p.pk]))     # not a form inside the page's form

    def test_no_answer_logs_a_line_and_sets_a_follow_up_for_tomorrow(self):
        r = self.post(outcome="no_answer", text="Rang 8 times")
        self.assertContains(r, "Call logged")
        self.p.refresh_from_db()
        self.assertIn("No answer. Rang 8 times", self.p.notes)
        self.assertEqual(self.p.status, "contacted")
        self.assertEqual(self.p.follow_up_on, timezone.localdate() + timedelta(days=1))

    def test_chosen_follow_up_date_wins_and_notes_are_kept(self):
        self.p.notes = "Earlier note"
        self.p.save()
        self.post(outcome="reached", text="Wants a quote", follow_up="2026-11-03")
        self.p.refresh_from_db()
        self.assertTrue(self.p.notes.startswith("Earlier note\n"))
        self.assertEqual(self.p.follow_up_on, date(2026, 11, 3))

    def test_not_interested_closes_it(self):
        self.p.follow_up_on = date(2026, 11, 1)
        self.p.save()
        self.post(outcome="not_interested", follow_up="2026-11-09")
        self.p.refresh_from_db()
        self.assertEqual(self.p.status, "not_a_fit")

    def test_bad_input_is_explained_and_saves_nothing(self):
        self.assertContains(self.post(outcome="bogus"), "Pick what happened")
        self.assertContains(self.post(outcome="reached", follow_up="soon"), "date doesn")
        self.p.refresh_from_db()
        self.assertEqual(self.p.notes, "")

    def test_needs_permission_and_post(self):
        self.client.logout()
        u = get_user_model().objects.create_user("nobody", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.post(reverse("prospect_log_call", args=[self.p.pk]), {"outcome": "reached"}).status_code, 403)
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse("prospect_log_call", args=[self.p.pk])).status_code, 404)


class LeadSourceTests(FormBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        Job.objects.all().update(created_at=timezone.now() - timedelta(days=400))

    def mk(self, source, sold=False, total=0, paid=0):
        j = Job.objects.get(pk=self.job1.pk)
        j.pk = j.job_number = None
        j.name, j.hcp_id, j.completed_at = "", "", None
        j.lead_source, j.sold_at, j.contract_total_cents = source, (date.today() if sold else None), total
        j.save()
        if paid:
            inv = Invoice.objects.create(job=j, status="sent")
            Payment.objects.create(invoice=inv, method="check", amount_cents=paid, received_at=date.today())
        return j

    def test_report_groups_sources_ignoring_case_and_spaces(self):
        self.mk("Referral", sold=True, total=1_000_000, paid=400_000)
        self.mk("referral ")
        self.mk("Google", sold=True, total=500_000)
        self.mk("")
        Prospect.objects.create(name="A", source="Website")
        Prospect.objects.create(name="B", source="Website", status="converted")
        today = date.today()
        rows, tot = leads.source_report(today - timedelta(days=7), today)
        by = {r["source"].strip().casefold(): r for r in rows}
        self.assertEqual(by["referral"]["jobs"], 2)
        self.assertEqual(by["referral"]["sold"], 1)
        self.assertEqual(str(by["referral"]["close_rate"]), "50.0")
        self.assertEqual(by["referral"]["revenue_cents"], 400_000)
        self.assertEqual(by["website"]["prospects"], 2)
        self.assertEqual(by["website"]["converted"], 1)
        self.assertEqual(by["(no source)"]["jobs"], 1)
        self.assertEqual(tot["jobs"], 4)
        self.assertEqual(tot["sold_cents"], 1_500_000)

    def test_only_leads_inside_the_period_count(self):
        old = self.mk("Referral")
        Job.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=200))
        today = date.today()
        rows, tot = leads.source_report(today - timedelta(days=7), today)
        self.assertEqual(tot["jobs"], 0)

    def test_page_renders_and_asks_for_a_known_period_only(self):
        self.mk("Referral", sold=True, total=100_000)
        r = self.client.get(reverse("lead_sources") + "?period=bogus")
        self.assertContains(r, "Lead sources")
        self.assertContains(r, "Referral")
        self.assertContains(r, "/request/")
        self.assertEqual(self.client.get(reverse("lead_sources") + "?period=all").status_code, 200)

    def test_page_needs_the_sales_report_permission(self):
        self.client.logout()
        u = get_user_model().objects.create_user("plain", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("lead_sources")).status_code, 403)
