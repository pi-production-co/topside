"""Tests: reminders places."""
# ruff: noqa
from .common import (
    BrandSettings,
    CENSUS_HIT,
    CENSUS_MISS,
    Communication,
    Contact,
    Crew,
    Decimal,
    Employee,
    MyDayBase,
    PipelineTestBase,
    Property,
    ReminderBase,
    ReminderSent,
    ScheduleEntry,
    StringIO,
    Subcontractor,
    TestCase,
    URLError,
    ValidationError,
    call_command,
    datetime,
    geocoding,
    get_messages,
    get_user_model,
    mock,
    override_settings,
    places,
    ps,
    rem,
    reverse,
    smsmod,
    time,
    timedelta,
    timezone,
)


class GeocodingTests(TestCase):
    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_census_hit_returns_six_decimal_coordinates(self):
        with mock.patch.object(geocoding, "_fetch_json", return_value=CENSUS_HIT) as f:
            self.assertEqual(geocoding.geocode_address("12 Oak St, Little Rock, AR"), (Decimal("34.746500"), Decimal("-92.289600")))
        self.assertIn("geocoding.geo.census.gov", f.call_args[0][0])
        self.assertIn("12+Oak+St", f.call_args[0][0])

    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_no_match_or_blank_address_returns_none(self):
        with mock.patch.object(geocoding, "_fetch_json", return_value=CENSUS_MISS):
            self.assertIsNone(geocoding.geocode_address("Nowhere Lane"))
        with mock.patch.object(geocoding, "_fetch_json") as f:
            self.assertIsNone(geocoding.geocode_address("   "))
            f.assert_not_called()

    @override_settings(GOOGLE_MAPS_API_KEY="K")
    def test_google_is_the_fallback_when_census_misses(self):
        google = {"status": "OK", "results": [{"geometry": {"location": {"lat": 35.1, "lng": -92.4}}}]}
        with mock.patch.object(geocoding, "_fetch_json", side_effect=[CENSUS_MISS, google]) as f:
            self.assertEqual(geocoding.geocode_address("1 Main"), (Decimal("35.100000"), Decimal("-92.400000")))
        self.assertIn("maps.googleapis.com", f.call_args_list[1][0][0])

    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_failures_never_raise(self):
        for bad in (URLError("offline"), TimeoutError(), ValueError("bad json")):
            with mock.patch.object(geocoding, "_fetch_json", side_effect=bad):
                self.assertIsNone(geocoding.geocode_address("1 Main"))
        with mock.patch.object(geocoding, "_fetch_json", return_value={"result": {"addressMatches": [{"coordinates": {}}]}}):
            self.assertIsNone(geocoding.geocode_address("1 Main"))

    def test_needs_geocode_rules(self):
        p = Property(address="1 Main", latitude=None, longitude=None)
        self.assertTrue(geocoding.needs_geocode(p, ["notes"]))                          # no coordinates yet
        p.latitude, p.longitude = Decimal("1"), Decimal("2")
        self.assertFalse(geocoding.needs_geocode(p, ["notes"]))                         # unrelated edit
        self.assertTrue(geocoding.needs_geocode(p, ["address"]))                        # address changed
        self.assertFalse(geocoding.needs_geocode(p, ["address", "latitude"]))           # hand-typed coordinates win
        p.latitude = None
        self.assertFalse(geocoding.needs_geocode(p, ["longitude"]))


class GeocodingAdminTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.contact = Contact.objects.create(name="Pat Customer")
        patcher = mock.patch.object(geocoding, "_fetch_json", return_value=CENSUS_HIT)
        self.fetch = patcher.start()
        self.addCleanup(patcher.stop)
        override = override_settings(GOOGLE_MAPS_API_KEY="")
        override.enable()
        self.addCleanup(override.disable)

    def add_payload(self, **kw):
        data = {"contact": self.contact.pk, "address": "12 Oak St", "city": "Little Rock", "state": "AR", "zip_code": "72201", "latitude": "", "longitude": "", "notes": "",
                "buildings-TOTAL_FORMS": "0", "buildings-INITIAL_FORMS": "0", "buildings-MIN_NUM_FORMS": "0", "buildings-MAX_NUM_FORMS": "1000"}
        data.update(kw)
        return data

    def test_new_property_gets_coordinates(self):
        r = self.client.post(reverse("admin:core_property_add"), self.add_payload())
        self.assertEqual(r.status_code, 302)
        p = Property.objects.get(address="12 Oak St")
        self.assertEqual((p.latitude, p.longitude), (Decimal("34.746500"), Decimal("-92.289600")))
        self.assertIn("12 Oak St, Little Rock, AR 72201", self.fetch.call_args[0][0].replace("+", " ").replace("%2C", ","))

    def test_hand_typed_coordinates_are_kept_and_not_looked_up(self):
        self.client.post(reverse("admin:core_property_add"), self.add_payload(latitude="30.5", longitude="-90.5"))
        p = Property.objects.get(address="12 Oak St")
        self.assertEqual((p.latitude, p.longitude), (Decimal("30.500000"), Decimal("-90.500000")))
        self.fetch.assert_not_called()

    def test_editing_address_relocates_but_editing_notes_does_not(self):
        p = Property.objects.create(contact=self.contact, address="12 Oak St", city="Little Rock", state="AR", latitude=Decimal("1"), longitude=Decimal("2"))
        url = reverse("admin:core_property_change", args=[p.pk])
        base = self.add_payload(zip_code="", latitude="1", longitude="2")
        self.client.post(url, {**base, "notes": "dog in yard"})
        self.fetch.assert_not_called()
        self.client.post(url, {**base, "address": "99 Elm St"})
        self.assertEqual(self.fetch.call_count, 1)
        p.refresh_from_db()
        self.assertEqual(p.latitude, Decimal("34.746500"))

    def test_failed_lookup_still_saves_and_warns(self):
        self.fetch.return_value = CENSUS_MISS
        r = self.client.post(reverse("admin:core_property_add"), self.add_payload(address="Nowhere"), follow=True)
        self.assertTrue(Property.objects.filter(address="Nowhere", latitude__isnull=True).exists())
        self.assertTrue(any("find 'Nowhere' on the map" in str(m) for m in get_messages(r.wsgi_request)) or "find &#x27;Nowhere&#x27; on the map" in r.content.decode())

    def test_property_added_inline_on_a_contact_is_located(self):
        data = {
            "name": "Pat Customer", "phone": "", "email": "", "preferred_contact": "sms", "source": "", "hcp_id": "",
            "people-TOTAL_FORMS": "0", "people-INITIAL_FORMS": "0", "properties-TOTAL_FORMS": "1", "properties-INITIAL_FORMS": "0", "properties-MIN_NUM_FORMS": "0", "properties-MAX_NUM_FORMS": "1000",
            "properties-0-address": "7 Birch Ct", "properties-0-city": "Conway", "properties-0-state": "AR", "properties-0-zip_code": "72032",
            "properties-0-latitude": "", "properties-0-longitude": "", "properties-0-notes": "", "properties-0-contact": self.contact.pk,
        }
        r = self.client.post(reverse("admin:core_contact_change", args=[self.contact.pk]), data)
        self.assertEqual(r.status_code, 302, r.content.decode()[:2000] if r.status_code != 302 else "")
        p = Property.objects.get(address="7 Birch Ct")
        self.assertEqual(p.latitude, Decimal("34.746500"))


class GeocodeCommandTests(PipelineTestBase):
    def test_backfills_only_missing_and_reports_misses(self):
        c = Contact.objects.create(name="X")
        have = Property.objects.create(contact=c, address="1 Have", latitude=Decimal("1"), longitude=Decimal("2"))
        need = Property.objects.create(contact=c, address="2 Need", city="Conway", state="AR")
        miss = Property.objects.create(contact=c, address="3 Missing", city="Conway", state="AR")
        def fake(address):
            return (Decimal("35"), Decimal("-92")) if "2 Need" in address else None
        out = StringIO()
        with mock.patch.object(geocoding, "geocode_address", side_effect=fake), mock.patch("time.sleep"):
            call_command("geocode_properties", stdout=out)
        have.refresh_from_db(); need.refresh_from_db(); miss.refresh_from_db()
        self.assertEqual(have.latitude, Decimal("1.000000"))
        self.assertEqual(need.latitude, Decimal("35.000000"))
        self.assertIsNone(miss.latitude)
        self.assertIn("Located 1 of 2", out.getvalue())
        self.assertIn("3 Missing", out.getvalue())

    def test_nothing_to_do_message(self):
        out = StringIO()
        call_command("geocode_properties", stdout=out)
        self.assertIn("already has coordinates", out.getvalue())


class PlacesWidgetTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.contact = Contact.objects.create(name="Pat")

    def pages(self):
        return [self.client.get(reverse("admin:core_property_add")), self.client.get(reverse("admin:core_contact_change", args=[self.contact.pk]))]

    @override_settings(GOOGLE_MAPS_API_KEY="KEY123", GOOGLE_PLACES_BIAS="")
    def test_address_box_gets_suggestions_when_a_key_is_set(self):
        for r in self.pages():
            html = r.content.decode()
            self.assertIn('data-places-key="KEY123"', html)
            self.assertIn("core/address_places.js", html)
            self.assertNotIn("data-places-bias", html)

    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_plain_text_box_without_a_key(self):
        for r in self.pages():
            self.assertNotIn("data-places-key", r.content.decode())

    @override_settings(GOOGLE_MAPS_API_KEY="K", GOOGLE_PLACES_BIAS="34.74,-92.29")
    def test_bias_is_passed_when_valid_and_ignored_when_junk(self):
        self.assertIn('data-places-bias="34.74,-92.29"', self.pages()[0].content.decode())
        with override_settings(GOOGLE_PLACES_BIAS="nonsense"):
            self.assertNotIn("data-places-bias", self.pages()[0].content.decode())
        self.assertEqual((places.parse_bias("1,2"), places.parse_bias("91,0"), places.parse_bias(""), places.parse_bias("a,b")), ((1.0, 2.0), None, None, None))

    @override_settings(GOOGLE_MAPS_API_KEY="KEY123")
    def test_only_the_address_field_is_a_places_box_and_saving_still_works(self):
        html = self.pages()[0].content.decode()
        self.assertEqual(html.count("data-places-key"), 1)
        with mock.patch("core.geocoding._fetch_json", return_value={}):
            r = self.client.post(reverse("admin:core_property_add"), {"contact": self.contact.pk, "address": "12 Oak St", "city": "Conway", "state": "AR", "zip_code": "72032", "latitude": "35.088100", "longitude": "-92.442100", "notes": "", "buildings-TOTAL_FORMS": "0", "buildings-INITIAL_FORMS": "0", "buildings-MIN_NUM_FORMS": "0", "buildings-MAX_NUM_FORMS": "1000"})
        self.assertEqual(r.status_code, 302)
        p = Property.objects.get(address="12 Oak St")
        self.assertEqual((str(p.latitude), str(p.longitude)), ("35.088100", "-92.442100"))   # picked position is kept, not re-geocoded

    def test_inline_rows_added_later_use_the_same_widget(self):
        with override_settings(GOOGLE_MAPS_API_KEY="KEY123"):
            html = self.client.get(reverse("admin:core_contact_change", args=[self.contact.pk])).content.decode()
        self.assertIn("properties-__prefix__-address", html)
        self.assertGreaterEqual(html.count("data-places-key"), 1)


# ---------------------------------------------------------------------------
# r26: appointment reminder texts
# ---------------------------------------------------------------------------
class SmsTests(TestCase):
    def test_normalize(self):
        n = smsmod.normalize
        self.assertEqual(n("(501) 555-0123"), "+15015550123")
        self.assertEqual(n("1-501-555-0123"), "+15015550123")
        self.assertEqual(n("+44 20 7946 0958"), "+442079460958")
        for bad in ("", None, "555-0123", "12345", "+12"):
            self.assertEqual(n(bad), "")

    def test_not_configured_never_calls_out(self):
        with mock.patch.dict("os.environ", {}, clear=True), mock.patch.object(smsmod, "_post") as post:
            self.assertFalse(smsmod.configured())
            with self.assertRaises(smsmod.SmsError):
                smsmod.send("5015550123", "hi")
            post.assert_not_called()

    def test_sends_with_from_or_messaging_service(self):
        env = {"TWILIO_ACCOUNT_SID": "ACx", "TWILIO_AUTH_TOKEN": "t", "TWILIO_FROM": "+15005550006"}
        with mock.patch.dict("os.environ", env), mock.patch.object(smsmod, "_post", return_value={"sid": "SM1"}) as post:
            self.assertEqual(smsmod.send("5015550123", "hi"), "SM1")
            self.assertEqual(post.call_args[0][1], {"To": "+15015550123", "Body": "hi", "From": "+15005550006"})
        with mock.patch.dict("os.environ", {**env, "TWILIO_FROM": "MG123"}), mock.patch.object(smsmod, "_post", return_value={}) as post:
            smsmod.send("5015550123", "hi")
            self.assertEqual(post.call_args[0][1]["MessagingServiceSid"], "MG123")
        with mock.patch.dict("os.environ", env), self.assertRaises(smsmod.SmsError):
            smsmod.send("123", "hi")


class ReminderMessageTests(ReminderBase):
    def test_default_message_fills_every_blank(self):
        self.brand(company_name="Summit Roofing")
        v = self.visit()
        text = rem.render_message(v)
        self.assertIn("Hi Pat,", text)
        self.assertIn("Summit Roofing", text)
        self.assertIn("install", text)
        self.assertIn("12 Oak St, Little Rock", text)
        self.assertIn("STOP", text)
        self.assertNotIn("{", text)

    def test_company_name_ending_in_a_period_does_not_double_it(self):
        self.brand(company_name="Summit Roofing Co.")
        self.assertIn("this is Summit Roofing Co. A reminder", rem.render_message(self.visit()))

    def test_broken_template_falls_back_and_form_rejects_it(self):
        v = self.visit()
        BrandSettings.objects.filter(pk=1).update(reminder_message="Hi {nope}") if BrandSettings.objects.filter(pk=1).exists() else None
        b = self.brand()
        BrandSettings.objects.filter(pk=1).update(reminder_message="Hi {first_name} {")
        self.assertIn("Hi Pat", rem.render_message(v, BrandSettings.objects.get(pk=1)))
        from django.core.exceptions import ValidationError
        for bad in ("Hi {nope}", "Hi {", "{0}"):
            b.reminder_message = bad
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                b.clean()
        b.reminder_message = "Hi {first_name}, see you {day} at {time}."
        b.clean()


class ReminderSendTests(ReminderBase):
    def test_send_one_logs_everything_and_never_doubles(self):
        v = self.visit()
        row = rem.send_one(v.pk, manual=True, now=self.now)
        self.assertEqual((row.status, row.provider_id, row.to_number), ("sent", "SMabc", "+15015550123"))
        c = Communication.objects.get(job=self.hayes)
        self.assertEqual((c.channel, c.direction), ("sms", "out"))
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(v.pk, now=self.now)
        self.assertEqual(self.post.call_count, 1)
        v.starts_at += timedelta(hours=1)
        v.ends_at += timedelta(hours=1)
        v.save()
        rem.send_one(v.pk, now=self.now)                                         # moved: reminded again
        self.assertEqual(self.post.call_count, 2)

    def test_refuses_opted_out_past_cancelled_and_numberless(self):
        v = self.visit()
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(sms_opt_out=True)
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(v.pk, now=self.now)
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(sms_opt_out=False, phone="")
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(v.pk, now=self.now)
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(phone="5015550123")
        ScheduleEntry.objects.filter(pk=v.pk).update(status="cancelled")
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(v.pk, now=self.now)
        past = self.visit(hours_from_now=-3)
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(past.pk, now=self.now)
        self.assertEqual(self.post.call_count, 0)

    def test_twilio_stop_reply_marks_customer_do_not_text(self):
        v = self.visit()
        self.post.side_effect = smsmod.SmsError("unsubscribed", smsmod.OPTED_OUT_CODE)
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(v.pk, now=self.now)
        self.assertTrue(Contact.objects.get(pk=self.hayes.primary_contact_id).sms_opt_out)
        self.assertEqual(ReminderSent.objects.get().status, "failed")
        self.assertEqual(Communication.objects.count(), 0)

    def test_failure_is_recorded_without_blocking_retry(self):
        v = self.visit()
        self.post.side_effect = smsmod.SmsError("boom")
        with self.assertRaises(smsmod.SmsError):
            rem.send_one(v.pk, now=self.now)
        self.post.side_effect = None
        rem.send_one(v.pk, now=self.now)
        self.assertEqual(sorted(ReminderSent.objects.values_list("status", flat=True)), ["failed", "sent"])


class ReminderPlanTests(ReminderBase):
    def test_plan_rows(self):
        a = self.visit()
        self.visit(kind="delivery")
        self.visit(status="cancelled")
        self.visit(hours_from_now=80)                                            # beyond two days
        other = self.job("scheduled", name="No Phone", address="1 A St")
        self.visit(job=other)
        sms_off = self.job("scheduled", name="Never Text", address="2 B St")
        Contact.objects.filter(pk=sms_off.primary_contact_id).update(phone="5015550199", sms_opt_out=True)
        self.visit(job=sms_off)
        caller = self.job("scheduled", name="Phone Person", address="3 C St")
        Contact.objects.filter(pk=caller.primary_contact_id).update(phone="5015550188", preferred_contact="call")
        self.visit(job=caller)
        rows = {r["contact"].name: r for r in rem.plan(self.now, days=1)}
        self.assertEqual(set(rows), {"Pat Hayes", "No Phone", "Never Text", "Phone Person"})
        self.assertEqual((rows["Pat Hayes"]["state"], rows["Pat Hayes"]["auto"]), ("ready", True))
        self.assertEqual(rows["No Phone"]["state"], "skip")
        self.assertEqual(rows["Never Text"]["state"], "skip")
        self.assertEqual((rows["Phone Person"]["state"], rows["Phone Person"]["auto"]), ("ready", False))
        rem.send_one(a.pk, now=self.now)
        self.assertEqual({r["contact"].name: r for r in rem.plan(self.now, days=1)}["Pat Hayes"]["state"], "sent")


class ReminderAutoTests(ReminderBase):
    def tomorrow_visit(self, **kw):
        local = timezone.localtime(self.now)
        s = timezone.make_aware(datetime.combine(local.date() + timedelta(days=1), time(8, 0)))
        return ScheduleEntry.objects.create(job=kw.pop("job", self.hayes), kind="install", starts_at=s, ends_at=s + timedelta(hours=8), assigned_crew=self.crew, **kw)

    def test_off_by_default_and_too_early_and_unconfigured(self):
        self.tomorrow_visit()
        self.assertIn("off", rem.run_auto(self.now)["note"])
        self.brand(reminders_on=True, reminder_send_hour=16)
        early = self.now.replace(hour=9)
        self.assertIn("early", rem.run_auto(early)["note"])
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertIn("not set up", rem.run_auto(self.now)["note"])
        self.assertEqual(self.post.call_count, 0)

    def test_sends_tomorrows_once_only(self):
        v = self.tomorrow_visit()
        later = self.job("scheduled", name="Later", address="9 Z St")
        Contact.objects.filter(pk=later.primary_contact_id).update(phone="5015550177")
        s = v.starts_at + timedelta(days=1)
        ScheduleEntry.objects.create(job=later, kind="install", starts_at=s, ends_at=s + timedelta(hours=4), assigned_crew=self.crew)
        self.brand(reminders_on=True, reminder_send_hour=16)
        r = rem.run_auto(self.now)
        self.assertEqual((r["sent"], r["failed"]), (1, 0))
        self.assertEqual(self.post.call_count, 1)
        rem.run_auto(self.now)
        rem.run_auto(self.now + timedelta(hours=1))
        self.assertEqual(self.post.call_count, 1)

    def test_failures_retry_up_to_three_times(self):
        self.tomorrow_visit()
        self.brand(reminders_on=True, reminder_send_hour=16)
        self.post.side_effect = smsmod.SmsError("down")
        for _ in range(5):
            rem.run_auto(self.now)
        self.assertEqual(self.post.call_count, rem.MAX_TRIES)

    def test_management_command_runs(self):
        from io import StringIO

        from django.core.management import call_command
        out = StringIO()
        call_command("send_reminders", stdout=out)
        self.assertIn("Reminders:", out.getvalue())


class ReminderPageTests(ReminderBase):
    def test_page_lists_visits_and_send_button_works(self):
        v = self.visit()
        html = self.client.get(reverse("reminders")).content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertIn("data-send", html)
        r = self.client.post(reverse("reminder_send"), '{"entry": %d}' % v.pk, content_type="application/json").json()
        self.assertTrue(r["ok"], r)
        self.assertIn("Sent", self.client.get(reverse("reminders")).content.decode())
        r = self.client.post(reverse("reminder_send"), '{"entry": %d}' % v.pk, content_type="application/json").json()
        self.assertFalse(r["ok"])
        self.assertFalse(self.client.post(reverse("reminder_send"), '{"entry": "x"}', content_type="application/json").json()["ok"])
        self.assertEqual(self.client.post(reverse("reminder_send"), '{"entry": 99999}', content_type="application/json").status_code, 404)
        self.assertEqual(self.client.get(reverse("reminder_send")).status_code, 405)

    def test_buttons_off_when_not_configured(self):
        self.visit()
        with mock.patch.dict("os.environ", {}, clear=True):
            html = self.client.get(reverse("reminders")).content.decode()
        self.assertIn("isn&#x27;t set up yet", html.replace("isn't", "isn&#x27;t")) if "isn't" in html else self.assertIn("set up yet", html)
        self.assertIn("disabled", html)

    def test_permissions(self):
        u = get_user_model().objects.create_user("nobody", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("reminders")).status_code, 403)
        self.assertEqual(self.client.post(reverse("reminder_send"), '{"entry": 1}', content_type="application/json").status_code, 403)

    def test_customer_name_is_escaped(self):
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(name="<b>Bold</b> Pat")
        self.visit()
        self.assertNotIn("<b>Bold</b>", self.client.get(reverse("reminders")).content.decode())

    def test_branding_form_has_reminder_fields(self):
        html = self.client.get(reverse("admin:core_brandsettings_change", args=[self.brand().pk])).content.decode()
        for name in ("reminders_on", "reminder_send_hour", "reminder_message"):
            self.assertIn(f'name="{name}"', html)


class PeopleSortTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.dc = Employee.objects.create(name="DC Roofing", role="laborer", phone="501-555-0100")
        self.em = Employee.objects.create(name="Emedin Perez", role="laborer", email="e@example.com")
        self.keep = Employee.objects.create(name="Miguel", role="laborer")
        self.j = self.job()
        t = timezone.now() + timedelta(days=2)
        self.v = ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=t, ends_at=t + timedelta(hours=8))
        self.v.employees.set([self.dc, self.keep])
        self.crew = Crew.objects.create(name="A", lead=self.dc)
        self.crew.members.set([self.dc, self.keep])

    def test_people_excludes_staff_and_logins(self):
        names = [p.name for p in ps.people()]
        self.assertIn("DC Roofing", names)
        self.assertNotIn("Sam Sales", names)          # sales role
        linked = Employee.objects.create(name="Has Login", role="laborer", user=self.boss)
        self.assertNotIn(linked.name, [p.name for p in ps.people()])

    def test_convert_moves_visits_crews_and_deactivates(self):
        r = ps.convert([(self.dc.pk, "DC Roofing LLC")])
        self.assertEqual((r["converted"], r["new"], r["visits"]), (1, 1, 1))
        sub = Subcontractor.objects.get(company="DC Roofing LLC")
        self.assertEqual((sub.contact_name, sub.phone), ("DC Roofing", "501-555-0100"))
        self.v.refresh_from_db(); self.dc.refresh_from_db(); self.crew.refresh_from_db()
        self.assertEqual(self.v.assigned_subcontractor, sub)
        self.assertEqual([e.pk for e in self.v.employees.all()], [self.keep.pk])
        self.assertFalse(self.dc.active)
        self.assertIsNone(self.crew.lead)
        self.assertEqual([m.pk for m in self.crew.members.all()], [self.keep.pk])

    def test_same_company_name_merges(self):
        r = ps.convert([(self.dc.pk, "DC Roofing"), (self.em.pk, "dc roofing")])
        self.assertEqual((r["converted"], r["new"], r["merged"]), (2, 1, 1))
        self.assertEqual(Subcontractor.objects.count(), 1)
        self.assertEqual(Subcontractor.objects.get().email, "e@example.com")

    def test_blank_company_uses_name_and_existing_sub_kept(self):
        existing = Subcontractor.objects.create(company="Emedin Perez")
        v2 = ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=self.v.starts_at, ends_at=self.v.ends_at, assigned_subcontractor=existing)
        v2.employees.set([self.em])
        ps.convert([(self.em.pk, "")])
        v2.refresh_from_db()
        self.assertEqual(v2.assigned_subcontractor, existing)
        self.assertEqual(v2.employees.count(), 0)
        self.assertEqual(Subcontractor.objects.count(), 1)

    def test_staff_and_unknown_skipped(self):
        r = ps.convert([(self.rep.pk, "Sam"), (99999, "Nope")])
        self.assertEqual((r["converted"], r["skipped"]), (0, 2))
        self.rep.refresh_from_db()
        self.assertTrue(self.rep.active)

    def test_page(self):
        r = self.client.get(reverse("people_sort"))
        self.assertContains(r, "DC Roofing")
        r = self.client.post(reverse("people_sort"), {f"kind_{self.dc.pk}": "sub", f"company_{self.dc.pk}": "DC Roofing",
                                                      f"kind_{self.em.pk}": "emp"}, follow=True)
        self.assertContains(r, "moved to Subcontractors")
        self.dc.refresh_from_db(); self.em.refresh_from_db()
        self.assertFalse(self.dc.active)
        self.assertTrue(self.em.active)
        self.assertContains(self.client.post(reverse("people_sort"), {}, follow=True), "nothing changed")

    def test_page_permission(self):
        u = get_user_model().objects.create_user("nope", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("people_sort")).status_code, 403)
        self.assertEqual(self.client.post(reverse("people_sort"), {}).status_code, 403)


class WeatherTests(MyDayBase):
    """Forecast flags: Open-Meteo is replaced by a fake; WEATHER_ENABLED is off in the test runner so nothing else touches the network."""
    def setUp(self):
        super().setUp()
        from .. import weather
        weather._cache.clear()
        self.weather = weather
        self.today = timezone.localdate()
        site = self.job1.site
        site.latitude, site.longitude = 35.1, -92.4
        site.save()
        self.rain = {1: 70}          # day offset -> chance of rain
        self.wind = {}
        self.fail = False
        self.on = override_settings(WEATHER_ENABLED=True)
        self.on.enable()
        self.addCleanup(self.on.disable)
        self.addCleanup(weather._cache.clear)

        def fake(url):
            if self.fail:
                from urllib.error import URLError
                raise URLError("down")
            days = [self.today + timedelta(days=i) for i in range(8)]
            return {"daily": {
                "time": [d.isoformat() for d in days],
                "precipitation_probability_max": [self.rain.get(i, 10) for i in range(8)],
                "precipitation_sum": [0.4 if self.rain.get(i, 10) >= 40 else 0 for i in range(8)],
                "wind_speed_10m_max": [self.wind.get(i, 8) for i in range(8)],
            }}
        self.patch = mock.patch.object(weather, "_fetch_json", fake)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.boss = get_user_model().objects.create_superuser("wxboss", password="pw")

    def test_flags_rain_and_wind_days_only(self):
        self.wind = {2: 30}
        f = self.weather.forecast()
        self.assertEqual(f[self.today + timedelta(days=1)]["text"], "70% rain")
        self.assertEqual(f[self.today + timedelta(days=2)]["text"], "wind 30 mph")
        self.assertFalse(f[self.today]["risky"])

    def test_unreachable_service_means_no_forecast_and_no_error(self):
        self.fail = True
        self.assertEqual(self.weather.forecast(), {})
        self.fail = False                                      # service back, but a failure is remembered for a few minutes
        self.assertEqual(self.weather.forecast(), {})
        self.weather._cache.clear()
        self.assertTrue(self.weather.forecast())
        self.weather._cache.clear()
        self.fail = True
        self.weather.forecast()
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_setting_can_switch_it_off(self):
        with override_settings(WEATHER_ENABLED=False):
            self.assertEqual(self.weather.forecast(), {})

    def test_location_is_the_middle_of_geocoded_properties_or_the_setting(self):
        self.assertEqual(self.weather.location(), (35.1, -92.4))
        with override_settings(WEATHER_LAT="30.5", WEATHER_LON="-90.1"):
            self.assertEqual(self.weather.location(), (30.5, -90.1))
        Property.objects.update(latitude=None, longitude=None)
        self.assertIsNone(self.weather.location())
        self.assertEqual(self.weather.forecast(), {})

    def test_watch_lists_roof_visits_on_risky_days_only(self):
        roof = self.visit(days=1, kind="install")
        self.visit(days=1, kind="delivery")                    # not weather-sensitive
        self.visit(days=3, kind="install")                     # fine day
        rows = self.weather.watch(self.today)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["count"], 1)
        self.assertEqual(rows[0]["visits"][0]["id"], roof.pk)
        self.assertEqual(rows[0]["text"], "70% rain")

    def test_dashboard_card(self):
        self.visit(days=1, kind="install")
        self.client.force_login(self.boss)
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, 'id="db-weather"')
        self.assertContains(r, "70% rain")
        self.rain = {}
        self.weather._cache.clear()
        self.assertNotContains(self.client.get(reverse("dashboard")), 'id="db-weather"')

    def test_visit_list_badge(self):
        self.visit(days=1, kind="tearoff")
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("visit_list")), "70% rain")

    def test_board_day_header_chip(self):
        self.client.force_login(self.boss)
        # the rainy day is tomorrow; start the board there so a week that snaps to Monday never hides it (this failed on Sundays)
        r = self.client.get(reverse("schedule_board"), {"start": (self.today + timedelta(days=1)).isoformat()})
        self.assertContains(r, 'class="sb-wx"')
        self.assertContains(r, "70% rain")

    def test_crew_get_a_note_when_today_is_risky(self):
        self.visit(days=0, kind="install")
        self.rain = {0: 80}
        self.client.force_login(self.al_user)
        self.assertContains(self.client.get(reverse("myday")), "Weather today: 80% rain")
        self.assertContains(self.client.get(reverse("field_mode")), "Weather today: 80% rain")
        self.rain = {}
        self.weather._cache.clear()
        self.assertNotContains(self.client.get(reverse("myday")), "Weather today")


class MapLocationsTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        from .. import map_locations
        self.ml = map_locations
        self.a = self.job("scheduled", name="A Person", address="1 Oak St").site
        self.b = self.job("scheduled", name="B Person", address="2 Oak St").site
        self.c = self.job("scheduled", name="C Person", address="3 Oak St").site
        self.c.latitude, self.c.longitude = 35.0, -92.0
        self.c.save()

    def test_counts_and_run_locates_only_the_missing_and_lists_misses(self):
        from decimal import Decimal
        self.assertEqual((self.ml.counts()["missing"], self.ml.counts()["located"]), (2, 1))

        def fake(address):
            return (Decimal("35.1"), Decimal("-92.4")) if "1 Oak" in address else None
        with mock.patch("core.geocoding.geocode_address", fake):
            found, missed = self.ml.run(pause=0)
        self.assertEqual((found, missed), (1, [self.b.pk]))
        self.a.refresh_from_db()
        self.assertEqual(float(self.a.latitude), 35.1)
        self.assertEqual(self.ml.counts()["missing"], 1)
        self.assertFalse(self.ml.is_running())
        self.assertEqual([p.pk for p in self.ml.missed_properties()], [self.b.pk])

    def test_page_start_and_status_are_owner_only(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("map_locations")), 'id="ml-located">1<')
        with mock.patch("core.map_locations.threading.Thread") as t:
            self.client.post(reverse("map_locations"))
        t.return_value.start.assert_called_once()
        self.ml._update(running=False)
        data = self.client.get(reverse("map_locations_status")).json()
        self.assertEqual((data["total"], data["missing"]), (3, 2))
        u = get_user_model().objects.create_user("lim2", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("map_locations")).status_code, 403)

    def test_nothing_to_do_says_so(self):
        self.a.latitude = self.a.longitude = self.b.latitude = self.b.longitude = 35
        self.a.save(); self.b.save()
        self.assertIn("already has", self.ml.start())
