"""Tests: reviews."""
# ruff: noqa
from .common import (
    BROWSER,
    BrandSettings,
    Communication,
    Contact,
    Invoice,
    InvoiceLine,
    Job,
    LOCMEM,
    Payment,
    REMINDER_DEFAULT,
    REVIEW_LINK,
    ReviewBase,
    ReviewRequest,
    StageDefinition,
    _mail,
    mock,
    override_settings,
    rev,
    reverse,
    timedelta,
    timezone,
)


class ReviewPlanTests(ReviewBase):
    def test_finished_recent_jobs_are_ready_and_get_a_private_link(self):
        p = rev.plan(today=self.today)
        self.assertEqual([r["job"].pk for r in p["ready"]], [self.job.pk])
        row = p["ready"][0]
        self.assertEqual((row["customer"], row["days_ago"], row["can_text"], row["can_email"]), ("Pat Customer", 3, True, True))
        self.assertIn("Hi Pat, thank you for choosing Acme Roofing", row["message"])
        self.assertIn(f"/r/{row['req'].token}/", row["message"])
        self.assertTrue(row["sms_link"].startswith("sms:+15015550100?&body=Hi%20Pat"))
        self.assertTrue(row["mail_link"].startswith("mailto:pat@example.com?subject="))
        self.assertGreaterEqual(len(row["req"].token), 30)

    def test_who_is_left_out(self):
        old = Job.objects.create(site=self.job.site, primary_contact=self.contact, stage=self.job.stage, completed_at=self.today - timedelta(days=rev.WINDOW_DAYS + 1))
        notdone = Job.objects.create(site=self.job.site, primary_contact=self.contact, stage=self.job.stage)
        lost_stage = StageDefinition.objects.create(key="lost", label="Lost", sort_order=9)
        lost = Job.objects.create(site=self.job.site, primary_contact=self.contact, stage=lost_stage, completed_at=self.today - timedelta(days=2))
        ids = [r["job"].pk for r in rev.plan(today=self.today)["ready"]]
        self.assertEqual(ids, [self.job.pk])
        for j in (old, notdone, lost):
            self.assertNotIn(j.pk, ids)

    def test_outstanding_balance_is_shown(self):
        inv = Invoice.objects.create(job=self.job, status="sent")
        InvoiceLine.objects.create(invoice=inv, description="Roof", quantity=1, unit_price_cents=100000)
        Payment.objects.create(invoice=inv, method="check", amount_cents=40000, received_at=self.today)
        Invoice.objects.create(job=self.job, status="draft")
        self.assertEqual(rev.plan(today=self.today)["ready"][0]["balance"], 60000)

    def test_message_template_and_fallback(self):
        BrandSettings.objects.filter(pk=1).update(review_message="Thanks {first_name} from {company}! {link}")
        row = rev.plan(today=self.today)["ready"][0]
        self.assertTrue(row["message"].startswith("Thanks Pat from Acme Roofing! http") or row["message"].startswith("Thanks Pat from Acme Roofing! /r/"))
        BrandSettings.objects.filter(pk=1).update(review_message="Broken {oops")
        self.assertIn("thank you for choosing", rev.plan(today=self.today)["ready"][0]["message"])

    def test_branding_form_validates_review_settings(self):
        base = {"company_name": "X", "primary_color": "#7c3aed", "estimate_valid_days": "30", "reminder_send_hour": "16", "task_reminder_hour": "7", "card_fee_pct": "0", "reminder_message": REMINDER_DEFAULT, "_save": "Save"}
        url = reverse("admin:core_brandsettings_change", args=[1])
        for extra, expect in (({"review_url": "http://g.page/x"}, "must start with https"), ({"review_message": "Thanks {nope} {link}"}, "Unknown placeholder"),
                              ({"review_message": "Thanks, please review"}, "Put {link}"), ({"review_message": "Thanks {link"}, "stray")):
            with self.subTest(extra=extra):
                self.assertContains(self.client.post(url, {**base, **extra}), expect)
        r = self.client.post(url, {**base, "review_url": REVIEW_LINK, "review_message": "Thanks {first_name}! {link}"})
        self.assertEqual(r.status_code, 302)


class ReviewActionTests(ReviewBase):
    def test_marking_a_text_records_it_and_logs_a_message(self):
        d = self.act("mark_text")
        self.assertTrue(d["ok"], d)
        req = ReviewRequest.objects.get(job=self.job)
        self.assertEqual((req.status, req.channel, req.asked_count, req.asked_by_id), ("asked", "sms", 1, self.boss.pk))
        c = Communication.objects.get()
        self.assertEqual((c.channel, c.direction, c.job_id), ("sms", "out", self.job.pk))
        self.assertEqual(rev.plan(today=self.today)["ready"], [])
        self.assertEqual(rev.plan(today=self.today)["stats"]["asked"], 1)

    def test_cannot_ask_again_within_two_weeks_but_can_later(self):
        self.act("mark_text")
        d = self.act("mark_email")
        self.assertFalse(d["ok"])
        self.assertIn("Wait 14 days", d["error"])
        ReviewRequest.objects.filter(job=self.job).update(asked_at=timezone.now() - timedelta(days=15))
        self.assertTrue(self.act("mark_email")["ok"])
        self.assertEqual(ReviewRequest.objects.get(job=self.job).asked_count, 2)

    def test_needs_the_review_link(self):
        BrandSettings.objects.filter(pk=1).update(review_url="")
        d = self.act("mark_text")
        self.assertFalse(d["ok"])
        self.assertIn("review link", d["error"])
        self.assertFalse(ReviewRequest.objects.filter(status="asked").exists())

    def test_text_opt_out_and_missing_number(self):
        Contact.objects.filter(pk=self.contact.pk).update(sms_opt_out=True)
        self.assertIn("asked not to get texts", self.act("mark_text")["error"])
        Contact.objects.filter(pk=self.contact.pk).update(sms_opt_out=False, phone="")
        self.assertIn("no phone number", self.act("mark_text")["error"])
        Contact.objects.filter(pk=self.contact.pk).update(email="")
        self.assertIn("no email", self.act("mark_email")["error"])

    def test_send_text_goes_through_twilio_and_failures_change_nothing(self):
        with mock.patch("core.sms.configured", return_value=True), mock.patch("core.sms.send", return_value="SM1") as sent:
            self.assertTrue(self.act("send_text")["ok"])
        self.assertEqual(sent.call_count, 1)
        self.assertIn("/r/", sent.call_args[0][1])
        ReviewRequest.objects.filter(job=self.job).delete()
        Communication.objects.all().delete()
        with mock.patch("core.sms.send", side_effect=rev.sms.SmsError("Could not reach Twilio.")):
            d = self.act("send_text")
        self.assertFalse(d["ok"])
        self.assertFalse(ReviewRequest.objects.filter(status="asked").exists())
        self.assertFalse(Communication.objects.exists())

    def test_twilio_stop_reply_marks_the_customer_opted_out(self):
        with mock.patch("core.sms.send", side_effect=rev.sms.SmsError("blocked", rev.sms.OPTED_OUT_CODE)):
            self.act("send_text")
        self.contact.refresh_from_db()
        self.assertTrue(self.contact.sms_opt_out)

    @override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test")
    def test_send_email(self):
        self.assertTrue(self.act("send_email")["ok"])
        m = _mail.outbox[0]
        self.assertEqual((m.to, m.reply_to), (["pat@example.com"], ["office@acme.test"]))
        self.assertIn("/r/", m.body)
        self.assertIn("Acme Roofing", m.from_email)
        self.assertEqual(ReviewRequest.objects.get(job=self.job).channel, "email")

    def test_send_email_without_mail_set_up_or_when_it_fails(self):
        with override_settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}}):
            self.assertIn("not set up", self.act("send_email")["error"])
        with override_settings(MAILERS=LOCMEM), mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("down")):
            self.assertIn("could not be sent", self.act("send_email")["error"])
        self.assertFalse(ReviewRequest.objects.filter(status="asked").exists())

    def test_skip_and_ask_anyway(self):
        self.assertTrue(self.act("skip")["ok"])
        self.assertEqual(rev.plan(today=self.today)["ready"], [])
        self.assertIn("Ask anyway", self.client.get(reverse("review_requests")).content.decode())
        self.assertIn("chose not to ask", self.act("mark_text")["error"])
        self.act("unskip")
        self.assertEqual(len(rev.plan(today=self.today)["ready"]), 1)
        self.assertTrue(self.act("mark_text")["ok"])

    def test_bad_requests(self):
        import json as _json
        for body in ('{"job": "x", "action": "skip"}', '{"job": 99999, "action": "skip"}', '[]', f'{{"job": {self.job.pk}, "action": "zap"}}'):
            r = self.client.post(reverse("review_act"), body, content_type="application/json")
            self.assertEqual(r.json()["ok"], False, body)
        self.assertEqual(self.client.get(reverse("review_act")).status_code, 405)


class ReviewPermissionAndPageTests(ReviewBase):
    def test_page_lists_and_escapes(self):
        Contact.objects.filter(pk=self.contact.pk).update(name="<i>X</i> Pat")
        html = self.client.get(reverse("review_requests")).content.decode()
        self.assertNotIn("<i>X</i>", html)
        self.assertIn("Text from my phone", html)
        self.assertIn(reverse("review_requests"), self.client.get(reverse("admin:index")).content.decode())

    def test_warns_when_no_review_link(self):
        BrandSettings.objects.filter(pk=1).update(review_url="")
        self.assertIn("Add your Google review link first", self.client.get(reverse("review_requests")).content.decode())

    def test_who_may_use_it(self):
        self.client.force_login(self.laborer)
        self.assertEqual(self.client.get(reverse("review_requests")).status_code, 403)
        self.assertFalse(self.act("skip")["ok"])
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(reverse("review_requests")).status_code, 200)
        self.anon.logout()
        self.assertEqual(self.anon.get(reverse("review_requests")).status_code, 302)


class ReviewCustomerPageTests(ReviewBase):
    def setUp(self):
        super().setUp()
        self.req = self.asked()
        self.url = reverse("review_public", args=[self.req.token])

    def get(self, **kw):
        return self.anon.get(self.url, **{**BROWSER, **kw})

    def test_page_offers_the_review_and_a_private_message_equally(self):
        r = self.get()
        html = r.content.decode()
        self.assertContains(r, "Thank you, Pat!")
        self.assertIn(reverse("review_go", args=[self.req.token]), html)
        self.assertIn("Write to us privately", html)
        self.assertNotIn(REVIEW_LINK, html)                       # the real link is only reached through the tracked button
        self.assertEqual((r["X-Robots-Tag"], r["Referrer-Policy"]), ("noindex, nofollow", "same-origin"))

    def test_links_for_unasked_or_unknown_tokens_do_not_work(self):
        self.assertEqual(self.anon.get(reverse("review_public", args=["nope"])).status_code, 404)
        ReviewRequest.objects.filter(pk=self.req.pk).update(status="pending")
        self.assertEqual(self.get().status_code, 404)
        self.assertEqual(self.anon.get(reverse("review_go", args=[self.req.token])).status_code, 404)

    def test_open_and_click_tracking_ignores_staff_and_robots(self):
        self.get()
        self.get(HTTP_USER_AGENT="Slackbot-LinkExpanding 1.0")
        self.client.get(self.url, **BROWSER)
        req = ReviewRequest.objects.get(pk=self.req.pk)
        self.assertEqual(req.view_count, 1)
        self.assertIsNotNone(req.opened_at)
        self.assertIsNone(req.clicked_at)
        r = self.anon.get(reverse("review_go", args=[self.req.token]), **BROWSER)
        self.assertEqual((r.status_code, r["Location"]), (302, REVIEW_LINK))
        self.assertIsNotNone(ReviewRequest.objects.get(pk=self.req.pk).clicked_at)
        self.assertEqual(rev.plan(today=self.today)["asked"][0]["state"], "clicked")

    def test_private_feedback_is_saved_and_the_office_emailed(self):
        with override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test"):
            r = self.anon.post(self.url, {"message": "The gutter is bent.", "name": "Pat"}, follow=True, **BROWSER)
            self.assertContains(r, "Thank you for telling us")
            self.assertIn("Customer feedback", _mail.outbox[-1].subject)
        req = ReviewRequest.objects.get(pk=self.req.pk)
        self.assertIn("gutter is bent", req.feedback)
        c = Communication.objects.filter(direction="in").get()
        self.assertIn("gutter is bent", c.body)
        self.assertEqual(rev.plan(today=self.today)["asked"][0]["state"], "feedback")
        page = self.client.get(reverse("review_requests")).content.decode()
        self.assertIn("gutter is bent", page)

    def test_feedback_needs_text_and_cannot_be_spammed(self):
        self.assertContains(self.anon.post(self.url, {"message": " "}, follow=True, **BROWSER), "type your message")
        self.anon.post(self.url, {"message": "First"}, follow=True, **BROWSER)
        self.assertContains(self.anon.post(self.url, {"message": "Second"}, follow=True, **BROWSER), "just sent")
        self.assertEqual(Communication.objects.filter(direction="in").count(), 1)

    def test_feedback_is_shown_escaped_and_csrf_is_enforced(self):
        self.anon.post(self.url, {"message": "<script>alert(1)</script>"}, follow=True, **BROWSER)
        self.assertNotIn("<script>alert(1)</script>", self.client.get(reverse("review_requests")).content.decode())
        strict = self.client_class(enforce_csrf_checks=True)
        self.assertEqual(strict.post(self.url, {"message": "hi"}, **BROWSER).status_code, 403)
