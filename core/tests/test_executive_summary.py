"""Tests: the weekly executive summary (core/executive_summary.py, report email kind "executive")."""
# ruff: noqa
from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from .. import executive_summary as es, report_mail as rm
from ..models import Employee, Estimate, Feedback, Invoice, InvoiceLine, Job, Payment, Prospect, ReportEmail
from .common import DashboardBase

TZ = ZoneInfo("America/Chicago")
MONDAY = date(2026, 11, 16)                       # the week summarised is Mon Nov 9 to Sun Nov 15; the week before is Nov 2 to Nov 8


def at(day, hour=12):
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=TZ)


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        import shutil, tempfile
        from pathlib import Path
        from django.test import override_settings
        d = tempfile.mkdtemp()
        ov = override_settings(BACKUP_DIR=Path(d))                      # an empty backups folder, so the numbers do not depend on this computer's real backups
        ov.enable()
        self.addCleanup(ov.disable)
        self.addCleanup(shutil.rmtree, d, True)
        p = mock.patch("core.estimates.email_ready", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.boss_emp = Employee.objects.create(name="Boss Man", role="owner", email="boss@acme.test", user=self.boss, active=True)

    def lead(self, day, name="Lee"):
        p = Prospect.objects.create(name=name)
        Prospect.objects.filter(pk=p.pk).update(created_at=at(day))
        return p

    def row(self, label, section):
        s = next(x for x in self.summary["sections"] if x["title"] == section)
        return next(r for r in s["rows"] if r["label"] == label)


class Numbers(Base):
    def setUp(self):
        super().setUp()
        for d in (date(2026, 11, 9), date(2026, 11, 12), date(2026, 11, 15)):
            self.lead(d)                                              # this week: 3
        self.lead(date(2026, 11, 3))                                  # the week before: 1
        self.lead(date(2026, 11, 16))                                 # today: in neither week
        self.summary = es.build(MONDAY)

    def test_the_week_is_the_seven_days_ending_yesterday_and_the_seven_before(self):
        self.assertEqual(es.window(MONDAY), (date(2026, 11, 9), date(2026, 11, 15), date(2026, 11, 2), date(2026, 11, 8)))
        self.assertEqual(self.summary["range"], "Nov 9 to Nov 15")

    def test_new_leads_are_counted_for_each_week(self):
        r = self.row("New leads", "Sales")
        self.assertEqual((r["value"], r["prior"]), ("3", "1"))

    def test_jobs_sold_and_their_value(self):
        a = self.job("scheduled", name="Sold A", address="1 A St", contract_total_cents=1250000)
        b = self.job("scheduled", name="Sold B", address="2 B St", contract_total_cents=500000)
        old = self.job("scheduled", name="Old C", address="3 C St", contract_total_cents=900000)
        Job.objects.filter(pk=a.pk).update(sold_at=date(2026, 11, 10))
        Job.objects.filter(pk=b.pk).update(sold_at=date(2026, 11, 14))
        Job.objects.filter(pk=old.pk).update(sold_at=date(2026, 11, 4))
        s = es.build(MONDAY)
        self.summary = s
        self.assertEqual(self.row("Jobs sold", "Sales")["value"], "2")
        self.assertEqual(self.row("Value of jobs sold", "Sales")["value"], "$17,500")
        self.assertEqual(self.row("Value of jobs sold", "Sales")["prior"], "$9,000")

    def test_estimates_sent_and_waiting(self):
        j = self.job("estimate", name="Est", address="4 D St")
        e1 = Estimate.objects.create(job=j, status="sent")
        e2 = Estimate.objects.create(job=j, status="sent", version=2)
        Estimate.objects.filter(pk=e1.pk).update(sent_at=at(date(2026, 11, 11)))
        Estimate.objects.filter(pk=e2.pk).update(sent_at=at(date(2026, 11, 5)))
        s = es.build(MONDAY)
        self.summary = s
        self.assertEqual(self.row("Estimates sent", "Sales")["value"], "1")
        self.assertEqual(self.row("Estimates sent", "Sales")["prior"], "1")
        self.assertEqual(self.row("Estimates waiting for an answer now", "Sales")["value"], "2")

    def test_money_in_and_out(self):
        j = self.job("scheduled", name="Money", address="5 E St")
        inv = Invoice.objects.create(job=j, kind="final", status="sent")
        InvoiceLine.objects.create(invoice=inv, description="Roof", quantity=1, unit_price_cents=400000)
        Invoice.objects.filter(pk=inv.pk).update(sent_at=at(date(2026, 11, 10)))
        Payment.objects.create(invoice=inv, amount_cents=150000, method="check", received_at=at(date(2026, 11, 13)))
        s = es.build(MONDAY)
        self.summary = s
        self.assertEqual(self.row("Invoices sent", "Money")["value"], "1")
        self.assertEqual(self.row("Amount invoiced", "Money")["value"], "$4,000")
        self.assertEqual(self.row("Payments received", "Money")["value"], "$1,500")
        self.assertEqual(self.row("Payments received", "Money")["prior"], "$0")

    def test_the_things_waiting_on_you_are_listed_only_when_there_is_something(self):
        self.assertEqual([a["url_name"] for a in es.build(MONDAY)["attention"]], [])
        Feedback.objects.create(who="Pat", message="Where is it?")
        att = es.build(MONDAY)["attention"]
        self.assertEqual([(a["count"], a["url_name"]) for a in att], [(1, "admin:core_feedback_changelist")])

    def test_a_section_that_breaks_does_not_stop_the_email(self):
        with mock.patch("core.receivables.build", side_effect=RuntimeError("boom")):
            s = es.build(MONDAY)
        labels = [r["label"] for sec in s["sections"] for r in sec["rows"]]
        self.assertIn("Payments received", labels)
        self.assertNotIn("Owed to you now", labels)


class TheEmail(Base):
    def make(self, **kw):
        s = ReportEmail.objects.create(name="Weekly executive summary", kind="executive", frequency="weekly", weekday=0, send_hour=7, enabled=True, **kw)
        s.recipients.add(self.boss_emp)
        return s

    def test_it_goes_out_once_on_its_day_with_the_numbers_in_the_message_and_no_attachment(self):
        self.make()
        self.lead(date(2026, 11, 10))
        out = rm.run_due(at(MONDAY, 8))
        self.assertEqual(out["sent"], 1)
        m = mail.outbox[0]
        self.assertEqual(m.to, ["boss@acme.test"])
        self.assertEqual(m.subject, "Weekly executive summary - week of Nov 9")
        self.assertIn("Your week at a glance", m.body)
        self.assertIn("New leads: 1 (last week 0)", m.body)
        self.assertEqual(m.attachments, [])
        html = m.alternatives[0][0]
        self.assertIn("Needs you", html) if es.build(MONDAY)["attention"] else self.assertIn("Nothing is waiting on you right now", html)
        self.assertEqual(rm.run_due(at(MONDAY, 9))["sent"], 0)                               # not twice in a day

    def test_it_is_not_sent_on_other_days_or_before_the_hour(self):
        self.make()
        self.assertEqual(rm.run_due(at(MONDAY + timedelta(days=1), 8))["sent"], 0)
        self.assertEqual(rm.run_due(at(MONDAY, 6))["sent"], 0)

    def test_someone_who_cannot_open_the_money_pages_is_skipped_by_name(self):
        s = self.make()
        u = get_user_model().objects.create_user("lab", password="pw", is_staff=True)
        lab = Employee.objects.create(name="Lab Guy", role="laborer", email="lab@acme.test", user=u, active=True)
        s.recipients.add(lab)
        r = rm.send(s, at(MONDAY, 8))
        self.assertEqual(r["sent"], 1)
        self.assertEqual(r["skipped"], ["Lab Guy (cannot open this report)"])
        self.assertEqual([m.to for m in mail.outbox], [["boss@acme.test"]])

    def test_links_use_the_public_address_when_it_is_known(self):
        self.make()
        with self.settings(PUBLIC_URL="https://app.example.test"):
            Feedback.objects.create(who="Pat", message="x")
            rm.send(ReportEmail.objects.get(), at(MONDAY, 8))
        self.assertIn("https://app.example.test/app/", mail.outbox[0].body)
        self.assertIn("Open Topside", mail.outbox[0].body)


class SettingUpAndMenus(Base):
    def test_one_click_makes_it_switched_off_for_the_owners_and_executives_with_an_email(self):
        u = get_user_model().objects.create_user("exec", password="pw", is_staff=True)
        Employee.objects.create(name="Ex Ec", role="executive", email="ex@acme.test", user=u, active=True)
        noemail = get_user_model().objects.create_user("exec2", password="pw", is_staff=True)
        Employee.objects.create(name="No Mail", role="executive", user=noemail, active=True)
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("report_emails")), 're-quickstart')
        r = self.client.post(reverse("report_email_executive"), follow=True)
        s = ReportEmail.objects.get(kind="executive")
        self.assertEqual((s.enabled, s.frequency, s.weekday, s.send_hour), (False, "weekly", 0, 7))
        self.assertEqual(set(s.recipients.values_list("name", flat=True)), {"Boss Man", "Ex Ec"})
        self.assertContains(r, "It is switched off")
        self.assertNotContains(self.client.get(reverse("report_emails")), 're-quickstart')       # offered once
        self.client.post(reverse("report_email_executive"))
        self.assertEqual(ReportEmail.objects.filter(kind="executive").count(), 1)

    def test_a_laborer_cannot_set_it_up_and_does_not_see_the_report_emails_page(self):
        u = get_user_model().objects.create_user("lab2", password="pw", is_staff=True)
        Employee.objects.create(name="Lab", role="laborer", user=u)
        self.client.force_login(u)
        self.assertEqual(self.client.post(reverse("report_email_executive")).status_code, 403)

    def test_the_edit_page_offers_the_kind_and_a_test_send_works(self):
        s = ReportEmail.objects.create(name="Weekly executive summary", kind="executive", enabled=False)
        s.recipients.add(self.boss_emp)
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("report_email_edit", args=[s.pk])), "Weekly executive summary (the week at a glance)")
        self.client.post(reverse("report_email_action", args=[s.pk]), {"do": "test"})
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Your week at a glance", mail.outbox[0].body)
