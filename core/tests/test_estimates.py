"""Tests: estimates."""
# ruff: noqa
from .common import (
    BROWSER,
    BrandSettings,
    CommandError,
    Communication,
    Contract,
    DashboardBase,
    Estimate,
    EstimateBase,
    EstimateLine,
    Job,
    JobStageHistory,
    LOCMEM,
    Note,
    Permission,
    PriceBookItem,
    Property,
    ShareBase,
    StageDefinition,
    TestCase,
    _LogEntry,
    _mail,
    _subprocess,
    _sys,
    call_command,
    fu,
    get_user_model,
    mock,
    override_settings,
    reverse,
    settings,
    shr,
    timedelta,
    timezone,
)


class EstimatePrintTests(EstimateBase):
    def test_page_has_the_company_customer_lines_and_totals(self):
        r = self.page()
        self.assertEqual(r.status_code, 200)
        for text in ("Acme Roofing", "501-555-0199", "office@acme.test", "LIC-4242", "Pat Customer", "pat@example.com",
                     "12 Oak St, Little Rock, AR, 72201", "Architectural shingles", "Pipe boots", "$9,000.00", "$350.50",
                     "$9,350.50", "Tax (8.25%)", "$771.42", "$10,121.92", "Tear off one layer.", "50% deposit due at signing",
                     f"No. {self.job.job_number}-1", "Customer signature", "Valid until"):
            self.assertContains(r, text)
        self.assertEqual(self.est.total_cents, 1012192)

    def test_cost_and_margin_are_never_shown(self):
        r = self.page()
        for secret in ("312.34", "43.21", "6,246.80", "6246.8", "31234", "4321"):
            self.assertNotContains(r, secret, msg_prefix=secret)

    def test_no_tax_row_when_there_is_no_tax(self):
        self.est.tax_rate = 0
        self.est.save()
        self.assertNotContains(self.page(), "Tax (")

    def test_validity_follows_the_brand_setting(self):
        b = BrandSettings.objects.get(pk=1)
        b.estimate_valid_days = 0
        b.save()
        self.assertNotContains(self.page(), "Valid until")

    def test_good_better_best_print_together(self):
        g, b, bst = self.tier("good", 2, 800000), self.tier("better", 2, 1000000), self.tier("best", 2, 1300000)
        other = self.tier("good", 3, 555500)
        r = self.page(est=b)
        self.assertEqual([o["label"] for o in r.context["doc"]["options"]], ["Good", "Better", "Best"])
        for t in ("good roof", "better roof", "best roof", "$13,000.00", "Option chosen"):
            self.assertContains(r, t)
        self.assertNotContains(r, "$5,555.00")                                 # another version is not mixed in
        one = self.page(est=b, only="1")
        self.assertEqual([o["label"] for o in one.context["doc"]["options"]], ["Better"])
        self.assertNotContains(one, "good roof")
        self.assertNotContains(self.page(), "Option chosen")                    # a single estimate has no options

    def test_text_from_people_is_escaped(self):
        EstimateLine.objects.create(estimate=self.est, description="<script>alert(1)</script>", quantity=1, unit_price_cents=100)
        self.est.notes = "<img src=x onerror=alert(2)>"
        self.est.save()
        r = self.page()
        self.assertNotContains(r, "<script>alert(1)")
        self.assertNotContains(r, "<img src=x")
        self.assertContains(r, "&lt;script&gt;")

    def test_who_may_open_it(self):
        self.client.force_login(self.laborer)
        self.assertEqual(self.page().status_code, 403)
        self.client.force_login(self.office)
        self.assertEqual(self.page().status_code, 200)
        self.client.logout()
        self.assertEqual(self.page().status_code, 302)                          # to the login page
        self.assertEqual(self.client.get(reverse("estimate_print", args=[99999])).status_code, 302)

    def test_missing_estimate_is_a_404(self):
        self.assertEqual(self.client.get(reverse("estimate_print", args=[99999])).status_code, 404)

    def test_buttons_and_fields_are_on_the_admin_pages(self):
        link = reverse("estimate_print", args=[self.est.pk])
        self.assertContains(self.client.get(reverse("admin:core_estimate_change", args=[self.est.pk])), link)
        self.assertContains(self.client.get(reverse("admin:core_job_change", args=[self.job.pk]) + "?edit=1"), link)
        brand = self.client.get(reverse("admin:core_brandsettings_change", args=[1]))
        for name in ("company_phone", "license_number", "estimate_terms", "estimate_valid_days"):
            self.assertContains(brand, f'name="{name}"')
        r = self.client.get(reverse("admin:core_estimate_add"))
        self.assertContains(r, "Save the estimate first")


@override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test")
class EstimateEmailTests(EstimateBase):
    def send(self, est=None, **kw):
        data = {"to": "pat@example.com", "subject": "Your roof estimate", "message": "Hi Pat,\nHere you go.", **kw}
        return self.client.post(reverse("estimate_email", args=[(est or self.est).pk]), data, follow=True)

    def test_it_sends_a_branded_email_and_records_it(self):
        r = self.send()
        self.assertContains(r, "Emailed to pat@example.com")
        self.assertEqual(len(_mail.outbox), 1)
        m = _mail.outbox[0]
        self.assertEqual(m.to, ["pat@example.com"])
        self.assertEqual(m.subject, "Your roof estimate")
        self.assertIn("Acme Roofing", m.from_email)
        self.assertIn("crm@acme.test", m.from_email)
        self.assertEqual(m.reply_to, ["office@acme.test"])
        html = m.alternatives[0].content
        for text in ("Architectural shingles", "$10,121.92", "#1d4ed8", "Hi Pat,<br>Here you go.", "LIC-4242", "50% deposit due"):
            self.assertIn(text, html)
        self.assertIn("TOTAL $10,121.92", m.body)
        for secret in ("312.34", "43.21"):
            self.assertNotIn(secret, html + m.body)
        c = Communication.objects.get()
        self.assertEqual((c.channel, c.direction, c.job_id, c.contact_id), ("email", "out", self.job.pk, self.contact.pk))
        self.assertIn("pat@example.com", c.body)
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "sent")
        self.assertIsNotNone(self.est.sent_at)
        self.assertTrue(_LogEntry.objects.filter(object_id=str(self.est.pk), change_message__contains="Emailed to").exists())

    def test_all_options_go_in_one_email_and_all_become_sent(self):
        g, b = self.tier("good", 2), self.tier("better", 2)
        self.send(est=g)
        html = _mail.outbox[0].alternatives[0].content
        self.assertIn("good roof", html)
        self.assertIn("better roof", html)
        for e in (g, b):
            e.refresh_from_db()
            self.assertEqual(e.status, "sent")

    def test_accepted_estimates_stay_accepted(self):
        self.est.status = "accepted"
        self.est.save()
        self.send()
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "accepted")

    def test_bad_address_sends_nothing_and_changes_nothing(self):
        r = self.send(to="not-an-address")
        self.assertContains(r, "doesn&#x27;t look like an email address")
        self.assertEqual((len(_mail.outbox), Communication.objects.count()), (0, 0))
        self.est.refresh_from_db()
        self.assertEqual(self.est.status, "draft")

    def test_a_refused_message_shows_the_servers_reason(self):
        import smtplib
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=smtplib.SMTPDataError(450, b"The domain is not verified")):
            r = self.send()
        self.assertContains(r, "SMTPDataError: 450 The domain is not verified")

    def test_a_failed_send_changes_nothing(self):
        import smtplib
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=smtplib.SMTPAuthenticationError(535, b"bad password")):
            r = self.send()
        self.assertContains(r, "could not be sent")
        self.assertContains(r, "SMTPAuthenticationError: 535")           # the server's reply is shown so the cause can be found
        self.assertEqual(Communication.objects.count(), 0)
        self.est.refresh_from_db()
        self.assertEqual((self.est.status, self.est.sent_at), ("draft", None))

    def test_subject_cannot_smuggle_extra_headers(self):
        self.send(subject="Hello\r\nBcc: evil@example.com")
        self.assertEqual(_mail.outbox[0].subject, "Hello Bcc: evil@example.com")
        self.assertEqual(_mail.outbox[0].bcc, [])

    def test_message_and_descriptions_are_escaped_in_the_email(self):
        EstimateLine.objects.create(estimate=self.est, description="<b>bold</b>", quantity=1, unit_price_cents=100)
        self.send(message="<script>x</script>")
        html = _mail.outbox[0].alternatives[0].content
        self.assertNotIn("<script>x", html)
        self.assertNotIn("<b>bold</b>", html)

    def test_only_people_who_may_edit_estimates_can_send(self):
        self.client.force_login(self.laborer)
        self.assertEqual(self.send().status_code, 403)
        viewer = get_user_model().objects.create_user("v", password="pw", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_estimate"))
        self.client.force_login(viewer)
        self.assertEqual(self.page().status_code, 200)
        self.assertNotContains(self.page(), "Email to customer")
        self.assertEqual(self.client.post(reverse("estimate_email", args=[self.est.pk]), {"to": "a@b.co"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("estimate_email", args=[self.est.pk])).status_code, 405)
        self.assertEqual(len(_mail.outbox), 0)

    def test_the_form_is_prefilled_from_the_customer(self):
        r = self.page()
        self.assertEqual(r.context["to"], "pat@example.com")
        self.assertContains(r, "Your roof estimate from Acme Roofing")
        self.assertContains(r, "Hi Pat,")
        self.assertContains(r, 'action="%s"' % reverse("estimate_email", args=[self.est.pk]))

    @override_settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}})
    def test_when_mail_is_not_set_up_the_page_says_so_and_offers_a_mailto(self):
        r = self.page()
        self.assertContains(r, "Email isn't set up yet")
        self.assertContains(r, "mailto:pat@example.com")
        self.assertNotContains(r, 'name="message"')
        r = self.send()
        self.assertContains(r, "Email is not set up yet")
        self.assertEqual(Communication.objects.count(), 0)


class MailSettingsTests(TestCase):
    def ask(self, **env):
        import os
        base = {k: v for k, v in os.environ.items() if not k.startswith("CRM_SMTP") and k not in ("CRM_EMAIL_FROM", "DJANGO_DEBUG")}
        code = ("import os; os.environ['DJANGO_SETTINGS_MODULE']='config.settings'\n"
                "from django.conf import settings as s\n"
                "d=s.MAILERS['default']; o=d.get('OPTIONS',{})\n"
                "print(d['BACKEND']); print(o.get('host'), o.get('port'), o.get('username'), o.get('use_tls')); print(s.DEFAULT_FROM_EMAIL)")
        out = _subprocess.run([_sys.executable, "-c", code], cwd=str(settings.BASE_DIR), env={**base, **env}, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip().splitlines()

    def test_without_settings_email_only_prints_to_the_console(self):
        backend, opts, sender = self.ask()
        self.assertTrue(backend.endswith("console.EmailBackend"))
        self.assertEqual(sender, "crm@localhost")

    def test_smtp_settings_switch_real_sending_on(self):
        backend, opts, sender = self.ask(CRM_SMTP_HOST="smtp.example.com", CRM_SMTP_USER="office@acme.test", CRM_SMTP_PASSWORD="pw")
        self.assertTrue(backend.endswith("smtp.EmailBackend"))
        self.assertEqual(opts, "smtp.example.com 587 office@acme.test True")
        self.assertEqual(sender, "office@acme.test")
        _, opts, sender = self.ask(CRM_SMTP_HOST="h", CRM_SMTP_PORT="465", CRM_SMTP_TLS="0", CRM_SMTP_USER="u", CRM_EMAIL_FROM="estimates@acme.test")
        self.assertEqual(opts, "h 465 u False")
        self.assertEqual(sender, "estimates@acme.test")


class ShareLinkTests(ShareBase):
    def test_token_is_long_random_and_stable(self):
        self.assertGreaterEqual(len(self.token), 40)
        self.assertEqual(shr.ensure_token(Estimate.objects.get(pk=self.est.pk)), self.token)
        other = Estimate.objects.create(job=self.job, version=2)
        self.assertNotEqual(shr.ensure_token(other), self.token)

    def test_page_shows_estimate_and_never_cost_or_private_data(self):
        r = self.get()
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        for text in ("Acme Roofing", "Pat Customer", "12 Oak St", "Architectural shingles", "$10,121.92", "Accept estimate", "LIC-4242"):
            self.assertIn(text, html)
        for secret in ("312.34", "43.21", "501-555-0100", "pat@example.com"):
            self.assertNotIn(secret, html)
        self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(r["Referrer-Policy"], "same-origin")
        self.assertIn("no-store", r["Cache-Control"])

    def test_unknown_draft_and_replaced_links_are_a_polite_404(self):
        for url in (reverse("estimate_public", args=["nope"]), reverse("estimate_public", args=["x" * 70])):
            r = self.anon.get(url)
            self.assertEqual(r.status_code, 404)
            self.assertContains(r, "isn't available", status_code=404)
        Estimate.objects.filter(pk=self.est.pk).update(sent_at=None, status="draft")
        self.assertEqual(self.get().status_code, 404)
        Estimate.objects.filter(pk=self.est.pk).update(sent_at=timezone.now(), status="sent")
        new = shr.new_token(Estimate.objects.get(pk=self.est.pk))
        self.assertEqual(self.get().status_code, 404)
        self.assertEqual(self.anon.get(reverse("estimate_public", args=[new]), **BROWSER).status_code, 200)

    def test_views_are_counted_for_customers_only(self):
        self.get()
        self.get()
        self.get(HTTP_USER_AGENT="Slackbot-LinkExpanding 1.0")
        self.get(HTTP_USER_AGENT="")
        self.client.get(self.url, **BROWSER)                       # the boss is logged in: staff looking does not count
        e = Estimate.objects.get(pk=self.est.pk)
        self.assertEqual(e.view_count, 2)
        self.assertTrue(e.first_viewed_at and e.last_viewed_at)
        self.assertIn("Opened 2 times", shr.summary(e)["text"])

    def test_good_better_best_show_together_unless_shared_alone(self):
        self.three()
        html = self.get().content.decode()
        for label in ("Good", "Better", "Best"):
            self.assertIn(label, html)
        Estimate.objects.filter(pk=self.better.pk).update(share_only=True)
        html = self.get().content.decode()
        self.assertIn("better roof", html)
        self.assertNotIn("best roof", html)


class ShareAcceptTests(ShareBase):
    def test_accepting_records_everything(self):
        r = self.post({"action": "accept", "option": self.est.pk, "name": "Pat Customer", "agree": "1"}, REMOTE_ADDR="203.0.113.7")
        self.assertContains(r, "Your acceptance was received")
        self.assertContains(r, "Accepted by Pat Customer")
        e = Estimate.objects.get(pk=self.est.pk)
        self.assertEqual((e.status, e.decided_name, e.decided_ip, e.accepted_total_cents), ("accepted", "Pat Customer", "203.0.113.7", 1012192))
        self.assertIsNotNone(e.accepted_at)
        job = Job.objects.get(pk=self.job.pk)
        self.assertEqual(job.contract_total_cents, 1012192)
        self.assertEqual(job.stage.key, "contracted")
        self.assertIsNotNone(job.sold_at)
        c = Contract.objects.get()
        self.assertEqual((c.job_id, c.estimate_id, c.signer_name), (self.job.pk, self.est.pk, "Pat Customer"))
        self.assertTrue(Note.objects.filter(job=job, body__contains="accepted").exists())
        self.assertEqual(JobStageHistory.objects.filter(job=job, to_stage=self.contracted).count(), 1)

    def test_pick_one_of_three_and_the_others_are_declined(self):
        self.three()
        self.post({"action": "accept", "option": self.better.pk, "name": "Pat C", "agree": "1"})
        status = {e.tier: e.status for e in Estimate.objects.filter(job=self.job)}
        self.assertEqual(status, {"good": "declined", "better": "accepted", "best": "declined"})
        self.assertEqual(Job.objects.get(pk=self.job.pk).contract_total_cents, 700000)

    def test_cannot_accept_twice(self):
        self.post({"action": "accept", "option": self.est.pk, "name": "Pat C", "agree": "1"})
        r = self.post({"action": "accept", "option": self.est.pk, "name": "Someone Else", "agree": "1"})
        self.assertContains(r, "already accepted")
        self.assertEqual(Contract.objects.count(), 1)

    def test_other_jobs_option_is_rejected(self):
        site = Property.objects.create(contact=self.contact, address="9 Elm", city="LR")
        other_job = Job.objects.create(site=site, primary_contact=self.contact, stage=self.contracted)
        foreign = Estimate.objects.create(job=other_job, version=1, status="sent", sent_at=timezone.now())
        EstimateLine.objects.create(estimate=foreign, description="x", quantity=1, unit_price_cents=100)
        r = self.post({"action": "accept", "option": foreign.pk, "name": "Pat C", "agree": "1"})
        self.assertContains(r, "choose one of the options")
        self.assertEqual(Estimate.objects.get(pk=foreign.pk).status, "sent")

    def test_name_and_checkbox_are_required(self):
        self.assertContains(self.post({"action": "accept", "option": self.est.pk, "name": "P", "agree": "1"}), "full name")
        self.assertContains(self.post({"action": "accept", "option": self.est.pk, "name": "Pat C"}), "tick the box")
        self.assertEqual(Estimate.objects.get(pk=self.est.pk).status, "sent")

    def test_expired_estimate_cannot_be_accepted_online(self):
        Estimate.objects.filter(pk=self.est.pk).update(sent_at=timezone.now() - timedelta(days=45))
        html = self.get().content.decode()
        self.assertIn("expired", html)
        self.assertNotIn("Accept estimate", html)
        self.assertContains(self.post({"action": "accept", "option": self.est.pk, "name": "Pat C", "agree": "1"}), "has expired")
        BrandSettings.objects.filter(pk=1).update(estimate_valid_days=0)                 # 0 = never expires
        self.assertIn("Accept estimate", self.get().content.decode())

    def test_a_later_stage_job_is_not_moved_back(self):
        done = StageDefinition.objects.create(key="complete", label="Complete", sort_order=9)
        Job.objects.filter(pk=self.job.pk).update(stage=done)
        self.post({"action": "accept", "option": self.est.pk, "name": "Pat C", "agree": "1"})
        self.assertEqual(Job.objects.get(pk=self.job.pk).stage.key, "complete")
        self.assertEqual(Job.objects.get(pk=self.job.pk).contract_total_cents, 1012192)

    def test_nothing_changes_without_a_contracted_stage_defined(self):
        self.contracted.delete()
        self.post({"action": "accept", "option": self.est.pk, "name": "Pat C", "agree": "1"})
        self.assertEqual(Job.objects.get(pk=self.job.pk).stage.key, "lead")
        self.assertEqual(Estimate.objects.get(pk=self.est.pk).status, "accepted")

    def test_name_is_stored_as_text_and_shown_escaped(self):
        self.post({"action": "accept", "option": self.est.pk, "name": "<b>Pat</b> C", "agree": "1"})
        html = self.get().content.decode()
        self.assertNotIn("<b>Pat</b>", html)
        self.assertIn("&lt;b&gt;Pat&lt;/b&gt; C", html)


class ShareDeclineAskTests(ShareBase):
    def test_decline_marks_all_options_and_keeps_the_reason(self):
        self.three()
        r = self.post({"action": "decline", "reason": "Went with someone cheaper"})
        self.assertContains(r, "was declined")
        self.assertEqual({e.status for e in Estimate.objects.filter(job=self.job)}, {"declined"})
        self.assertTrue(Note.objects.filter(job=self.job, body__contains="someone cheaper").exists())
        self.assertNotContains(self.get(), "Accept estimate")
        self.assertContains(self.post({"action": "accept", "option": self.better.pk, "name": "Pat C", "agree": "1"}), "was declined")

    def test_question_is_saved_on_the_job(self):
        r = self.post({"action": "ask", "message": "Can you do it in May?", "name": "Pat", "reply_to": "501-555-0100"})
        self.assertContains(r, "question was sent")
        c = Communication.objects.get()
        self.assertEqual((c.direction, c.job_id, c.contact_id), ("in", self.job.pk, self.contact.pk))
        self.assertIn("Can you do it in May?", c.body)
        self.assertIn("501-555-0100", c.body)
        self.assertContains(self.post({"action": "ask", "message": " "}), "type your question")

    def test_questions_are_rate_limited(self):
        for i in range(shr.QUESTIONS_PER_HOUR):
            self.post({"action": "ask", "message": f"question {i}"})
        self.assertContains(self.post({"action": "ask", "message": "one more"}), "call us")
        self.assertEqual(Communication.objects.count(), shr.QUESTIONS_PER_HOUR)

    def test_unknown_action_and_wrong_method(self):
        self.assertContains(self.post({"action": "zap"}), "not understood")
        self.assertEqual(self.anon.put(self.url).status_code, 405)

    def test_csrf_is_enforced_for_customers(self):
        strict = self.client_class(enforce_csrf_checks=True)
        r = strict.post(self.url, {"action": "decline"}, **BROWSER)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(Estimate.objects.get(pk=self.est.pk).status, "sent")


@override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test")
class ShareMailTests(ShareBase):
    def test_office_and_customer_are_emailed_on_accept(self):
        self.post({"action": "accept", "option": self.est.pk, "name": "Pat Customer", "agree": "1"})
        by_to = {tuple(m.to): m for m in _mail.outbox}
        self.assertIn("Estimate accepted", by_to[("office@acme.test",)].subject)
        self.assertIn("$10,121.92", by_to[("office@acme.test",)].body)
        self.assertIn("We received your estimate acceptance", by_to[("pat@example.com",)].subject)

    def test_office_is_emailed_for_questions_and_declines(self):
        self.post({"action": "ask", "message": "When can you start?"})
        self.post({"action": "decline"})
        subjects = [m.subject for m in _mail.outbox]
        self.assertTrue(any("Question about estimate" in s for s in subjects))
        self.assertTrue(any("Estimate declined" in s for s in subjects))

    def test_a_mail_failure_never_undoes_an_acceptance(self):
        with mock.patch("core.estimate_share.send_mail", side_effect=OSError("smtp down")):
            r = self.post({"action": "accept", "option": self.est.pk, "name": "Pat Customer", "agree": "1"})
        self.assertContains(r, "Your acceptance was received")
        self.assertEqual(Estimate.objects.get(pk=self.est.pk).status, "accepted")

    def test_the_estimate_email_carries_the_link_and_turns_it_on(self):
        fresh = Estimate.objects.create(job=self.job, version=2)
        EstimateLine.objects.create(estimate=fresh, description="Roof", quantity=1, unit_price_cents=100000)
        self.client.post(reverse("estimate_email", args=[fresh.pk]), {"to": "pat@example.com", "subject": "S", "message": "Hi"}, follow=True)
        fresh = Estimate.objects.get(pk=fresh.pk)
        self.assertEqual(fresh.status, "sent")
        m = _mail.outbox[-1]
        link = f"/e/{fresh.share_token}/"
        self.assertIn(link, m.body)
        self.assertIn(link, m.alternatives[0].content)
        self.assertIn("View &amp; accept your estimate online", m.alternatives[0].content)
        self.assertEqual(self.anon.get(link, **BROWSER).status_code, 200)

    def test_a_failed_email_does_not_turn_the_link_on(self):
        fresh = Estimate.objects.create(job=self.job, version=2)
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("down")):
            self.client.post(reverse("estimate_email", args=[fresh.pk]), {"to": "pat@example.com", "subject": "S", "message": "Hi"}, follow=True)
        fresh = Estimate.objects.get(pk=fresh.pk)
        self.assertEqual((fresh.status, fresh.sent_at), ("draft", None))
        self.assertEqual(self.anon.get(reverse("estimate_public", args=[shr.ensure_token(fresh)]), **BROWSER).status_code, 404)


class ShareOfficeTests(ShareBase):
    def test_make_live_marks_draft_sent_and_replace_link(self):
        draft = Estimate.objects.create(job=self.job, version=2)
        EstimateLine.objects.create(estimate=draft, description="Roof", quantity=1, unit_price_cents=100000)
        page = self.page(draft).content.decode()
        self.assertIn("not live yet", page)
        self.assertNotIn("/e/", page)
        r = self.client.post(reverse("estimate_share", args=[draft.pk]), {"action": "live"}, follow=True)
        self.assertContains(r, "The customer link is live")
        draft.refresh_from_db()
        self.assertEqual(draft.status, "sent")
        self.assertIn(f"/e/{draft.share_token}/", r.content.decode())
        old = draft.share_token
        self.client.post(reverse("estimate_share", args=[draft.pk]), {"action": "new"}, follow=True)
        draft.refresh_from_db()
        self.assertNotEqual(draft.share_token, old)
        self.assertEqual(self.anon.get(reverse("estimate_public", args=[old]), **BROWSER).status_code, 404)

    def test_panel_shows_whether_the_customer_opened_it(self):
        self.assertIn("Not opened yet", self.page().content.decode())
        self.get()
        self.assertIn("Opened 1 time.", self.page().content.decode())
        self.post({"action": "accept", "option": self.est.pk, "name": "Pat Customer", "agree": "1"})
        self.assertIn("Accepted online by Pat Customer", self.page().content.decode())

    def test_only_people_who_can_change_estimates_may_share(self):
        self.client.force_login(self.laborer)
        self.assertEqual(self.client.post(reverse("estimate_share", args=[self.est.pk]), {"action": "new"}).status_code, 403)
        self.anon.logout()
        self.assertEqual(self.anon.post(reverse("estimate_share", args=[self.est.pk]), {"action": "new"}).status_code, 302)

    def test_admin_form_shows_status_without_the_secret(self):
        html = self.client.get(reverse("admin:core_estimate_change", args=[self.est.pk])).content.decode()
        self.assertIn("Not opened yet", html)
        self.assertNotIn(self.token, html)


class MailErrorDetailTests(TestCase):
    def test_server_reply_is_shown(self):
        import smtplib
        from core.estimates import mail_error_detail
        self.assertEqual(mail_error_detail(smtplib.SMTPDataError(450, b"The domain is not verified")), "SMTPDataError: 450 The domain is not verified")
        self.assertIn("a@b.com: 550", mail_error_detail(smtplib.SMTPRecipientsRefused({"a@b.com": (550, b"No such user")})))
        self.assertEqual(mail_error_detail(ValueError("secret")), "ValueError")                  # unknown errors never echo their text


class EstimateFlowTests(DashboardBase):
    def setUp(self):
        super().setUp()
        from ..models import Estimate, EstimateLine
        self.j = self.job("scheduled", name="Pat Hayes")
        self.e = Estimate.objects.create(job=self.j, version=1)
        EstimateLine.objects.create(estimate=self.e, description="Shingles", quantity=1, unit_price_cents=500000)
        self.overview = reverse("job_overview", args=[self.j.pk])
        self.edit = reverse("admin:core_estimate_change", args=[self.e.pk])

    def test_overview_lists_estimates_with_open_print_and_new(self):
        html = self.client.get(self.overview).content.decode()
        self.assertIn(self.edit, html)
        self.assertIn(reverse("estimate_print", args=[self.e.pk]), html)
        self.assertIn("Open and edit lines", html)
        self.assertIn("$5,000.00", html)
        self.assertIn(reverse("admin:core_estimate_add") + f"?job={self.j.pk}&amp;version=2", html.replace("&version", "&amp;version"))

    def test_limited_login_gets_no_estimate_links(self):
        self.limited_user("view_job")
        html = self.client.get(self.overview).content.decode()
        self.assertNotIn(self.edit, html)
        self.assertNotIn("Create estimate", html)

    def test_new_estimate_form_is_prefilled_and_save_stays_on_it(self):
        r = self.client.get(reverse("admin:core_estimate_add") + f"?job={self.j.pk}&version=2")
        self.assertEqual(r.context["adminform"].form.initial.get("version"), "2")
        post = {"job": self.j.pk, "version": 2, "tier": "single", "status": "draft", "tax_rate": "0", "notes": "", "_save": "1",
                "lines-TOTAL_FORMS": 0, "lines-INITIAL_FORMS": 0, "lines-MIN_NUM_FORMS": 0, "lines-MAX_NUM_FORMS": 1000}
        from ..models import Estimate
        prefix = [fs.formset.prefix for fs in r.context["inline_admin_formsets"]][0]
        post = {k.replace("lines-", prefix + "-"): v for k, v in post.items()}
        r = self.client.post(reverse("admin:core_estimate_add"), post)
        new = Estimate.objects.get(job=self.j, version=2)
        self.assertRedirects(r, reverse("admin:core_estimate_change", args=[new.pk]), fetch_redirect_response=False)

    def test_change_page_has_back_to_job_and_save_returns_to_job(self):
        html = self.client.get(self.edit).content.decode()
        self.assertIn(self.overview, html)
        r = self.client.get(self.edit)
        prefix = [fs.formset.prefix for fs in r.context["inline_admin_formsets"]][0]
        post = {"job": self.j.pk, "version": 1, "tier": "single", "status": "sent", "tax_rate": "0", "notes": "", "_save": "1",
                f"{prefix}-TOTAL_FORMS": 0, f"{prefix}-INITIAL_FORMS": 0, f"{prefix}-MIN_NUM_FORMS": 0, f"{prefix}-MAX_NUM_FORMS": 1000}
        r = self.client.post(self.edit, post)
        self.assertRedirects(r, self.overview, fetch_redirect_response=False)

    def test_list_shows_customer_address_and_open_and_print(self):
        html = self.client.get(reverse("admin:core_estimate_changelist")).content.decode()
        for want in ("Pat Hayes", self.j.site.address, self.edit, reverse("estimate_print", args=[self.e.pk])):
            self.assertIn(want, html)
        r = self.client.get(reverse("admin:core_estimate_changelist") + "?q=Hayes")
        self.assertContains(r, self.edit)

    def test_job_tab_is_a_read_only_list_with_open_link(self):
        r = self.client.get(reverse("admin:core_job_change", args=[self.j.pk]) + "?edit=1")
        self.assertContains(r, self.edit)
        self.assertContains(r, "Open estimate v1")


class EstimateWorkflowTests(DashboardBase):
    """r90: copy as a new version, mark accepted by staff, margin, price-book fill."""
    def setUp(self):
        super().setUp()
        from ..models import Estimate, EstimateLine, PriceBookItem
        self.j = self.job("estimate", name="Pat Hayes")
        self.item = PriceBookItem.objects.create(name="Architectural shingles", unit="sq", cost_cents=9000, price_cents=15000)
        self.good = Estimate.objects.create(job=self.j, version=1, tier="good", tax_rate="0.0800", notes="Good notes")
        self.best = Estimate.objects.create(job=self.j, version=1, tier="best")
        EstimateLine.objects.create(estimate=self.good, price_book_item=self.item, description="Shingles", quantity=10, unit_price_cents=15000, unit_cost_cents=9000)
        EstimateLine.objects.create(estimate=self.best, description="Premium", quantity=1, unit_price_cents=900000, unit_cost_cents=500000)
        self.Estimate = Estimate

    def accept(self, est, **post):
        data = {"how": "paper", "signer": "Pat Hayes", "deposit": "0", **post}
        return self.client.post(reverse("estimate_accept", args=[est.pk]), data)

    def test_copy_makes_next_version_drafts_of_every_option(self):
        self.good.status = "sent"
        self.good.save()
        self.client.post(reverse("estimate_copy", args=[self.good.pk]))
        new = self.Estimate.objects.filter(job=self.j, version=2)
        self.assertEqual(sorted(e.tier for e in new), ["best", "good"])
        g = new.get(tier="good")
        self.assertEqual((g.status, g.notes, str(g.tax_rate), g.share_token), ("draft", "Good notes", "0.0800", None))
        line = g.lines.get()
        self.assertEqual((line.quantity, line.unit_price_cents, line.unit_cost_cents, line.price_book_item_id), (10, 15000, 9000, self.item.pk))
        self.assertEqual(self.good.lines.count(), 1)            # the old one is untouched

    def test_copying_at_the_same_moment_as_someone_else_says_so_instead_of_crashing(self):
        """r367: the second of two simultaneous copies used to hit the version/tier rule and get an error page."""
        from unittest import mock
        from core import estimate_workflow as wf
        real = wf.version_group

        def someone_else_copies_first(est):
            self.Estimate.objects.create(job=self.j, version=2, tier="good")      # lands between picking the number and saving
            return real(est)

        with mock.patch.object(wf, "version_group", someone_else_copies_first):
            r = self.client.post(reverse("estimate_copy", args=[self.good.pk]), follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Someone else copied this job")
        self.assertEqual(self.Estimate.objects.filter(job=self.j, version=2).count(), 1)     # only theirs; nothing half-made of ours
        self.client.post(reverse("estimate_copy", args=[self.good.pk]))                       # trying again takes the next number
        self.assertEqual(sorted(e.tier for e in self.Estimate.objects.filter(job=self.j, version=3)), ["best", "good"])

    def test_copy_page_asks_first_and_get_changes_nothing(self):
        r = self.client.get(reverse("estimate_copy", args=[self.good.pk]))
        self.assertContains(r, "version 2")
        self.assertFalse(self.Estimate.objects.filter(version=2).exists())

    def test_staff_accept_sets_job_contract_note_and_declines_others(self):
        r = self.accept(self.good)
        self.assertEqual(r.status_code, 302)
        self.j.refresh_from_db()
        self.good.refresh_from_db()
        self.best.refresh_from_db()
        self.assertEqual(self.j.contract_total_cents, 162000)   # 150,000 + 8% tax -> $1,620.00
        self.assertIsNotNone(self.j.sold_at)
        self.assertEqual(self.j.stage.key, "contracted")
        self.assertEqual((self.good.status, self.best.status), ("accepted", "declined"))
        self.assertEqual(self.good.accepted_total_cents, 162000)
        self.assertEqual(self.j.contracts.count(), 1)
        self.assertTrue(self.j.notes.filter(body__contains="marked the Good option accepted").exists())

    def test_deposit_invoice_is_a_draft_for_the_percent(self):
        self.accept(self.good, deposit="30")
        inv = self.j.invoices.get()
        self.assertEqual((inv.kind, inv.status), ("deposit", "draft"))
        self.assertEqual(inv.total_cents, 48600)

    def test_cannot_accept_twice_or_an_empty_or_zero_estimate(self):
        self.accept(self.good)
        self.assertContains(self.accept(self.best), "already accepted")
        empty = self.Estimate.objects.create(job=self.j, version=3)
        self.assertContains(self.accept(empty), "no line items")

    def test_bad_input_is_refused_and_nothing_changes(self):
        self.assertContains(self.accept(self.good, how="nope"), "Choose how")
        self.assertContains(self.accept(self.good, deposit="150"), "0 to 100")
        self.assertContains(self.accept(self.good, deposit="abc"), "0 to 100")
        self.good.refresh_from_db()
        self.assertEqual(self.good.status, "draft")

    def test_login_without_change_permission_is_refused(self):
        self.limited_user("view_estimate")
        self.assertEqual(self.accept(self.good).status_code, 403)
        self.assertEqual(self.client.post(reverse("estimate_copy", args=[self.good.pk])).status_code, 403)
        self.good.refresh_from_db()
        self.assertEqual(self.good.status, "draft")

    def test_deposit_ignored_without_permission_to_add_invoices(self):
        self.limited_user("view_estimate", "change_estimate", "view_job", "change_job")
        self.accept(self.good, deposit="50")
        self.assertEqual(self.j.invoices.count(), 0)

    def test_margin_shown_to_cost_viewers_only(self):
        url = reverse("admin:core_estimate_change", args=[self.good.pk])
        self.assertContains(self.client.get(url), "Margin $600.00 (40%")
        self.limited_user("view_estimate", "change_estimate")
        self.assertNotContains(self.client.get(url), "Margin $")
        self.assertNotContains(self.client.get(reverse("admin:core_estimate_changelist")), "<th class=\"column-margin_col")

    def test_estimate_page_links_to_the_workflow(self):
        html = self.client.get(reverse("admin:core_estimate_change", args=[self.good.pk])).content.decode()
        self.assertIn(reverse("estimate_accept", args=[self.good.pk]), html)
        self.assertIn(reverse("estimate_copy", args=[self.good.pk]), html)
        self.assertIn("core/estimate_lines.js", html)

    def test_pricebook_lookup(self):
        d = self.client.get(reverse("pricebook_item", args=[self.item.pk])).json()
        self.assertEqual(d, {"description": "Architectural shingles", "price_cents": 15000, "cost_cents": 9000})
        self.limited_user("view_job")
        self.assertEqual(self.client.get(reverse("pricebook_item", args=[self.item.pk])).status_code, 403)


@override_settings(MAILERS=LOCMEM, DEFAULT_FROM_EMAIL="crm@acme.test")
class FollowUpTests(DashboardBase):
    """r91: sent estimates with no answer, and the reminder email."""
    def setUp(self):
        super().setUp()
        from ..models import Estimate, EstimateLine
        self.Estimate, self.EstimateLine = Estimate, EstimateLine
        self.j = self.job("estimate", name="Pat Hayes", address="12 Oak St")
        self.j.primary_contact.email = "pat@example.com"
        self.j.primary_contact.save()
        self.e = self.make(self.j, 1, 8)
        self.url = reverse("follow_ups")

    def make(self, job, version, days_ago, tier="single", status="sent"):
        e = self.Estimate.objects.create(job=job, version=version, tier=tier, status=status, sent_at=timezone.now() - timedelta(days=days_ago))
        self.EstimateLine.objects.create(estimate=e, description="Roof", quantity=1, unit_price_cents=900000)
        return e

    def remind(self, est=None, **kw):
        return self.client.post(self.url, {"estimate": (est or self.e).pk, **kw}, follow=True)

    def test_old_sent_estimate_is_due_and_recent_one_is_not(self):
        other = self.job("estimate", name="Dana Lee", address="9 Oak St")
        self.make(other, 1, 2)
        rows = fu.due(5)
        self.assertEqual([r["customer"] for r in rows], ["Pat Hayes"])
        self.assertEqual(len(fu.due(1)), 2)

    def test_answered_drafts_and_lost_jobs_are_left_out(self):
        for status in ("accepted", "declined", "draft"):
            j = self.job("estimate", name=status.title() + " Person", address="1 A St")
            self.make(j, 1, 20, status=status)
        lost = self.job("lost", name="Lost Person", address="2 B St")
        self.make(lost, 1, 20)
        self.assertEqual([r["customer"] for r in fu.due(5)], ["Pat Hayes"])

    def test_a_version_with_options_is_one_row_and_one_answer_removes_it(self):
        j = self.job("estimate", name="Opt Person", address="3 C St")
        self.make(j, 1, 9, "good")
        best = self.make(j, 1, 9, "best")
        self.assertEqual(len([r for r in fu.due(5) if r["customer"] == "Opt Person"]), 1)
        best.status = "accepted"
        best.save()
        self.assertEqual([r for r in fu.due(5) if r["customer"] == "Opt Person"], [])

    def test_page_lists_and_filters_by_days(self):
        self.assertContains(self.client.get(self.url), "Pat Hayes")
        self.assertContains(self.client.get(self.url + "?days=14"), "fu-none")
        self.assertContains(self.client.get(self.url + "?days=banana"), "Pat Hayes")      # falls back to the default

    def test_reminder_emails_with_link_records_note_and_resets_the_clock(self):
        r = self.remind()
        self.assertContains(r, "Reminder emailed to Pat Hayes")
        self.assertEqual(len(_mail.outbox), 1)
        m = _mail.outbox[0]
        self.assertEqual(m.to, ["pat@example.com"])
        self.assertIn("/e/", m.body)
        self.assertIn("12 Oak St", m.body)
        self.assertEqual(self.j.communications.filter(body__startswith=fu.PREFIX).count(), 1)
        self.assertEqual(fu.due(5), [])                       # just reminded, so quiet again
        row = fu.due(0)[0]
        self.assertEqual(row["reminders"], 1)

    def test_second_reminder_right_away_is_refused(self):
        self.remind()
        self.assertContains(self.remind(), "already sent")
        self.assertEqual(len(_mail.outbox), 1)

    def test_no_email_on_file_or_no_mail_setup(self):
        self.j.primary_contact.email = ""
        self.j.primary_contact.save()
        self.assertContains(self.remind(), "no email address")
        self.assertEqual(len(_mail.outbox), 0)
        self.assertContains(self.client.get(self.url), "No email on file")
        with override_settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}}):
            self.assertContains(self.client.get(self.url), "not set up")

    def test_failed_send_changes_nothing(self):
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("down")):
            self.assertContains(self.remind(), "could not be sent")
        self.assertEqual(self.j.communications.count(), 0)

    def test_view_only_login_sees_list_but_cannot_send(self):
        self.limited_user("view_estimate")
        html = self.client.get(self.url).content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertNotIn("Email a reminder", html)
        self.assertEqual(self.remind().redirect_chain, [])
        self.assertEqual(len(_mail.outbox), 0)

    def test_login_without_estimate_permission_is_refused(self):
        self.limited_user("view_job")
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_estimates_dashboard_links_to_the_page(self):
        html = self.client.get(reverse("admin:core_estimate_changelist")).content.decode()
        self.assertIn('id="es-follow"', html)
        self.assertIn(self.url, html)


class EstimateDashboardTests(DashboardBase):
    def setUp(self):
        super().setUp()
        from ..models import Estimate, EstimateLine
        self.Estimate, self.Line = Estimate, EstimateLine
        self.url = reverse("admin:core_estimate_changelist")

    def est(self, job, version=1, tier="single", status="draft", cents=100000, accepted_at=None):
        e = self.Estimate.objects.create(job=job, version=version, tier=tier, status=status, accepted_at=accepted_at)
        self.Line.objects.create(estimate=e, description="x", quantity=1, unit_price_cents=cents)
        return e

    def test_numbers(self):
        from .. import estimate_stats
        now = timezone.now()
        a, b, c, d = (self.job("scheduled", name=n) for n in ("A", "B", "C", "D"))
        self.est(a, status="sent", cents=300000)
        self.est(a, tier="good", status="sent", cents=200000)         # same proposal, an alternative: counts once at the biggest
        self.est(b, status="accepted", cents=500000, accepted_at=now)
        self.est(c, status="declined", cents=100000)
        self.est(d, status="draft", cents=40000)
        s = estimate_stats.build(now)
        self.assertEqual((s["out"]["n"], s["out"]["value"]), (1, "$3,000"))
        self.assertEqual((s["won_month"]["n"], s["won_month"]["value"]), (1, "$5,000"))
        self.assertEqual((s["draft"]["n"], s["draft"]["value"]), (1, "$400"))
        self.assertEqual(s["win_rate"], 50)
        self.assertEqual(s["avg_won"], "$5,000")

    def test_list_shows_cards_that_link_to_filters(self):
        self.est(self.job("scheduled", name="A"), status="sent", cents=250000)
        html = self.client.get(self.url).content.decode()
        for want in ('id="est-dash"', 'id="es-out"', "?status__exact=sent", "$2,500"):
            self.assertIn(want, html)
        self.assertIn("Saved views", html)

    def test_empty_list_has_no_cards(self):
        self.assertNotIn('id="est-dash"', self.client.get(self.url).content.decode())


class EstimateTrendTests(EstimateDashboardTests):
    def test_trend_months_and_csv(self):
        from .. import estimate_stats
        now = timezone.now()
        a, b = self.job("scheduled", name="A"), self.job("scheduled", name="B")
        self.est(a, status="accepted", cents=500000, accepted_at=now)
        self.est(b, status="accepted", cents=200000, accepted_at=now - timedelta(days=65))
        months = estimate_stats.build(now)["months"]
        self.assertEqual(len(months), 12)
        self.assertEqual((months[-1]["won_n"], months[-1]["won_dollars"]), (1, "$5,000"))
        self.assertEqual(sum(m["won_n"] for m in months), 2)
        html = self.client.get(self.url).content.decode()
        self.assertIn('id="es-trend"', html)
        r = self.client.get(self.url + "?trend_csv=1")
        self.assertEqual(r["Content-Type"], "text/csv")
        body = r.content.decode()
        self.assertTrue(body.startswith("Month,Proposals sent"))
        self.assertIn("5000.00", body)


class DemoEstimatesTests(DashboardBase):
    def test_demo_estimates_fill_the_dashboard_and_run_once(self):
        from django.core.management import call_command
        from .. import estimate_stats
        from ..demo import seed as demo_seed
        from ..models import Estimate
        for n in range(12):
            self.job("paid", name=f"Cust {n}", contract_total_cents=1000000 + n * 50000)
        made = demo_seed.add_estimates()
        self.assertGreater(made, 12)
        s = estimate_stats.build()
        self.assertGreater(s["out"]["n"], 0)
        self.assertGreater(s["draft"]["n"], 0)
        self.assertIsNotNone(s["win_rate"])
        self.assertTrue(s["reps"])
        self.assertEqual(demo_seed.add_estimates(), 0)
        self.assertEqual(Estimate.objects.count(), made)
        with self.settings(DEMO_MODE=False):
            from django.core.management.base import CommandError
            with self.assertRaises(CommandError):
                call_command("demo_add_estimates")


class EstimateMonthClickTests(EstimateDashboardTests):
    def test_bar_links_list_that_months_accepted_estimates(self):
        now = timezone.now()
        a, b = self.job("scheduled", name="Mia Thistle"), self.job("scheduled", name="Old Customer")
        self.est(a, status="accepted", cents=500000, accepted_at=now)
        self.est(b, status="accepted", cents=200000, accepted_at=now - timedelta(days=75))
        key = timezone.localtime(now).strftime("%Y-%m")
        html = self.client.get(self.url).content.decode()
        self.assertIn(f'href="?won_month={key}"', html)
        r = self.client.get(self.url + f"?won_month={key}")
        self.assertContains(r, "Mia Thistle")
        self.assertNotContains(r, "Old Customer")
        self.assertEqual(r.status_code, 200)

    def test_bad_month_value_is_ignored(self):
        self.est(self.job("scheduled", name="Mia Thistle"), status="accepted", accepted_at=timezone.now())
        r = self.client.get(self.url + "?won_month=nonsense")
        self.assertEqual(r.status_code, 200)



class DepositDefaultTests(EstimateWorkflowTests):
    def url(self, est):
        return reverse("estimate_accept", args=[est.pk])

    def test_over_1000_prefills_50_percent(self):
        r = self.client.get(self.url(self.best))          # 9,000.00
        self.assertContains(r, 'name="deposit" id="deposit" min="0" max="100" step="1" value="50"')
        self.assertContains(r, 'id="deposit-note"')

    def test_1000_or_less_prefills_zero(self):
        self.best.lines.update(unit_price_cents=100000)
        r = self.client.get(self.url(self.best))
        self.assertContains(r, 'value="0"')
        self.assertNotContains(r, 'id="deposit-note"')

    def test_existing_invoice_or_progress_billing_prefills_zero(self):
        from ..models import Invoice, SovLine
        SovLine.objects.create(job=self.j, description="Tear off", scheduled_cents=500000)
        self.assertContains(self.client.get(self.url(self.best)), 'value="0"')
        self.j.sov_lines.all().delete()
        Invoice.objects.create(job=self.j, kind="deposit")
        self.assertContains(self.client.get(self.url(self.best)), 'value="0"')

    def test_accepting_with_the_prefilled_50_makes_the_deposit(self):
        from ..models import Invoice
        self.accept(self.best, deposit="50")
        self.assertEqual(Invoice.objects.filter(job=self.j, kind="deposit").count(), 1)
