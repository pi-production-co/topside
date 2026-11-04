"""Tests: storm texts to customers who agreed to texts (core/storms.py), with the weather service and Twilio faked."""
# ruff: noqa
import json
import os
from datetime import datetime, timedelta, timezone as dtz
from unittest import mock

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from .. import sms, storms, texting
from ..models import CallSettings, Contact, Property, Prospect, StormBatch, StormEvent, StormRecipient, StormSettings, TextMessage
from .common import DashboardBase

ENV = {"TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_AUTH_TOKEN": "tok", "TWILIO_FROM": "+15015550100"}
SQUARE = {"type": "Polygon", "coordinates": [[[-92.5, 34.5], [-92.0, 34.5], [-92.0, 35.0], [-92.5, 35.0], [-92.5, 34.5]]]}


def feature(id="urn:1", event="Severe Thunderstorm Warning", hail="1.75", wind="60 MPH", ends=None, geometry=SQUARE):
    ends = ends or (timezone.now() - timedelta(hours=1)).isoformat()
    params = {}
    if hail:
        params["maxHailSize"] = [hail]
    if wind:
        params["maxWindGust"] = [wind]
    return {"id": id, "geometry": geometry, "properties": {"id": id, "event": event, "headline": "h", "areaDesc": "Faulkner, AR", "parameters": params,
                                                         "onset": (timezone.now() - timedelta(hours=2)).isoformat(), "ends": ends}}


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        c = CallSettings.current()
        c.texting = True
        c.save()
        self.s = StormSettings.current()
        self.s.enabled = True
        self.s.save()
        self.post = mock.patch.object(sms, "_post", return_value={"sid": "SM1"})
        self.post_mock = self.post.start()
        self.addCleanup(self.post.stop)
        # 10 AM local so sending is allowed unless a test says otherwise
        self.now = timezone.make_aware(datetime(2026, 11, 5, 10, 0))

    def person(self, name="Pat Lee", phone="501-555-0101", lon=-92.2, lat=34.7, agreed=True, **kw):
        c = Contact.objects.create(name=name, phone=phone, sms_consent_at=timezone.now() if agreed else None, **kw)
        Property.objects.create(contact=c, address="1 Oak St", city="Conway", state="AR", zip_code="72032", latitude=lat, longitude=lon)
        return c

    def event(self, **kw):
        e = StormEvent.objects.create(nws_id=kw.pop("nws_id", "urn:e1"), event="Severe Thunderstorm Warning", expires=self.now - timedelta(hours=1),
                                      onset=self.now - timedelta(hours=3), geometry=json.dumps(SQUARE), **kw)
        return e


class PollTests(Base):
    def run_poll(self, *features):
        with mock.patch.object(storms, "_fetch_json", return_value={"features": list(features)}):
            return storms.poll(self.now)

    def test_keeps_big_hail_and_tornado_ignores_small(self):
        n = self.run_poll(feature("a", hail="1.75"), feature("b", hail="0.75", wind="40 MPH"), feature("c", event="Tornado Warning", hail=None, wind=None), feature("d", event="Flood Warning"))
        self.assertEqual(n, 2)
        self.assertEqual(set(StormEvent.objects.values_list("nws_id", flat=True)), {"a", "c"})

    def test_wind_alone_qualifies(self):
        self.assertEqual(self.run_poll(feature("w", hail=None, wind="70 MPH")), 1)

    def test_repeat_poll_does_not_duplicate(self):
        self.run_poll(feature("a"))
        self.assertEqual(self.run_poll(feature("a")), 0)
        self.assertEqual(StormEvent.objects.count(), 1)

    def test_off_means_nothing_fetched(self):
        self.s.enabled = False
        self.s.save()
        with mock.patch.object(storms, "_fetch_json", side_effect=AssertionError("should not be called")):
            self.assertEqual(storms.poll(self.now), 0)

    def test_outage_is_recorded_not_raised(self):
        with mock.patch.object(storms, "_fetch_json", side_effect=OSError("down")):
            self.assertEqual(storms.poll(self.now), 0)
        self.s.refresh_from_db()
        self.assertIn("down", self.s.last_error)


class AudienceTests(Base):
    def test_only_agreed_people_inside_the_area(self):
        a = self.person("Pat Lee", "501-555-0101")
        self.person("Out Side", "501-555-0102", lon=-91.0)
        self.person("No Yes", "501-555-0103", agreed=False)
        opted = self.person("Stop Man", "501-555-0104")
        opted.sms_opt_out = True
        opted.save()
        res = storms.audience([self.event()], self.now)
        self.assertEqual([c.pk for c, _ in res["people"]], [a.pk])
        self.assertEqual(res["skips"]["never agreed to texts"], 1)
        self.assertEqual(res["skips"]["asked not to get texts"], 1)

    def test_same_number_counted_once_and_recent_storm_text_skipped(self):
        self.person("Pat Lee", "501-555-0101")
        self.person("Pat Lee Jr", "501-555-0101")
        r = storms.audience([self.event()], self.now)
        self.assertEqual(len(r["people"]), 1)
        b = StormBatch.objects.create(message="x")
        StormRecipient.objects.create(batch=b, phone="+15015550101", status="sent", sent_at=self.now - timedelta(days=5))
        r = storms.audience([self.event(nws_id="urn:e2")], self.now)
        self.assertEqual((len(r["people"]), r["skips"]["storm-texted recently"]), (0, 2))

    def test_unmapped_customers_are_counted(self):
        Contact.objects.create(name="No Map", phone="501-555-0150", sms_consent_at=timezone.now())
        self.assertEqual(storms.audience([self.event()], self.now)["unmapped"], 1)


class BatchTests(Base):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("stormboss", "b@x.com", "pw")
        self.a = self.person("Pat Lee", "501-555-0101")
        self.b = self.person("Bo Kim", "501-555-0102")
        self.e = self.event()

    def test_batch_is_frozen_and_capped(self):
        self.s.batch_cap = 1
        self.s.save()
        b = storms.make_batch([self.e.pk], self.boss, self.now)
        self.assertEqual((b.recipients.count(), b.over_cap, b.status), (1, 1, "draft"))

    def test_storm_still_in_effect_cannot_be_batched(self):
        e = StormEvent.objects.create(nws_id="urn:live", event="Tornado Warning", expires=self.now + timedelta(hours=1), geometry=json.dumps(SQUARE))
        with self.assertRaises(storms.StormError):
            storms.make_batch([e.pk], self.boss, self.now)

    def test_nothing_sends_before_approval(self):
        storms.make_batch([self.e.pk], self.boss, self.now)
        r = storms.send_due(self.now)
        self.assertEqual(r["sent"], 0)
        self.post_mock.assert_not_called()

    def test_approved_batch_sends_in_hours_with_stop_wording(self):
        b = storms.make_batch([self.e.pk], self.boss, self.now)
        storms.approve(b, self.boss, "Hi {first}, {company} here. Free roof check after the storm? Reply YES.", self.now)
        r = storms.send_due(self.now)
        self.assertEqual(r["sent"], 2)
        body = self.post_mock.call_args_list[0].args[-1] if self.post_mock.call_args_list[0].args else ""
        sent = TextMessage.objects.filter(direction="out").order_by("id")
        self.assertIn("Pat", sent[0].body)
        self.assertIn("STOP", sent[0].body)
        b.refresh_from_db()
        self.assertEqual(b.status, "done")

    def test_waits_outside_hours(self):
        b = storms.make_batch([self.e.pk], self.boss, self.now)
        storms.approve(b, self.boss, None, self.now)
        night = timezone.make_aware(datetime(2026, 11, 5, 21, 0))
        r = storms.send_due(night)
        self.assertEqual(r["sent"], 0)
        self.assertIn("Outside the sending hours", r["note"])
        self.assertEqual(storms.send_due(self.now)["sent"], 2)

    def test_stop_between_approval_and_send_is_respected(self):
        b = storms.make_batch([self.e.pk], self.boss, self.now)
        storms.approve(b, self.boss, None, self.now)
        self.b.sms_opt_out = True
        self.b.save()
        r = storms.send_due(self.now)
        self.assertEqual((r["sent"], r["skipped"]), (1, 1))

    def test_per_run_limit_and_cancel(self):
        b = storms.make_batch([self.e.pk], self.boss, self.now)
        storms.approve(b, self.boss, None, self.now)
        self.assertEqual(storms.send_due(self.now, limit=1)["sent"], 1)
        storms.cancel(b)
        self.assertEqual(storms.send_due(self.now)["sent"], 0)
        self.assertEqual(b.recipients.filter(status="pending").count(), 0)

    def test_off_switch_pauses_sending(self):
        b = storms.make_batch([self.e.pk], self.boss, self.now)
        storms.approve(b, self.boss, None, self.now)
        self.s.enabled = False
        self.s.save()
        self.assertEqual(storms.send_due(self.now)["sent"], 0)

    def test_message_rules(self):
        b = storms.make_batch([self.e.pk], self.boss, self.now)
        with self.assertRaises(storms.StormError):
            storms.approve(b, self.boss, "", self.now)
        with self.assertRaises(storms.StormError):
            storms.approve(b, self.boss, "x" * 400, self.now)
        self.assertIn("STOP", storms.render("Hi {first}", self.a, [self.e]))


class ReplyTests(Base):
    def test_yes_to_a_storm_text_makes_a_lead_once(self):
        boss = get_user_model().objects.create_superuser("rboss", "b@x.com", "pw")
        c = self.person("Pat Lee", "501-555-0101")
        e = self.event()
        b = storms.make_batch([e.pk], boss, self.now)
        storms.approve(b, boss, None, self.now)
        storms.send_due(self.now)
        rec = texting.ingest("+15015550101", "YES please", sid="SM9", now=self.now + timedelta(minutes=5))
        p = Prospect.objects.get(phone=c.phone)
        self.assertEqual((p.source, rec.prospect_id), ("Storm text", p.pk))
        self.assertIn("Answered the storm text", p.notes)
        texting.ingest("+15015550101", "Thursday works", sid="SM10", now=self.now + timedelta(minutes=9))
        self.assertEqual(Prospect.objects.filter(phone=c.phone).count(), 1)

    def test_unrelated_text_from_a_customer_makes_no_lead(self):
        self.person("Pat Lee", "501-555-0101")
        texting.ingest("+15015550101", "hello", sid="SM11", now=self.now)
        self.assertEqual(Prospect.objects.count(), 0)


class PageTests(Base):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("pageboss", "b@x.com", "pw")
        self.client.force_login(self.boss)
        self.now = timezone.now()                     # the page uses the real clock
        self.person()
        self.e = self.event()

    def test_page_lists_storm_with_count_then_prepare_and_approve(self):
        r = self.client.get(reverse("storms"))
        self.assertContains(r, "Storm texts")
        self.assertContains(r, "Severe Thunderstorm Warning")
        r = self.client.post(reverse("storm_prepare"), {"event": [str(self.e.pk)]}, follow=True)
        self.assertContains(r, "1 person will get this text")
        b = StormBatch.objects.get()
        r = self.client.post(reverse("storm_batch", args=[b.pk]), {"action": "approve", "message": "Hi {first}! Free roof check? Reply YES. Reply STOP to opt out."}, follow=True)
        self.assertContains(r, "Approved")
        b.refresh_from_db()
        self.assertEqual((b.status, b.approved_by_id), ("approved", self.boss.pk))

    def test_settings_save(self):
        r = self.client.post(reverse("storms"), {"enabled": "on", "state": "ar", "min_hail_in": "1.5", "min_wind_mph": "65", "batch_cap": "400", "send_from_hour": "9",
                                                  "send_to_hour": "18", "repeat_days": "20", "message": "Hi {first}. Reply STOP to opt out."}, follow=True)
        self.assertContains(r, "settings saved")
        s = StormSettings.current()
        self.assertEqual((s.state, float(s.min_hail_in), s.batch_cap, s.send_to_hour), ("AR", 1.5, 400, 18))

    def test_no_permission_no_page(self):
        self.client.force_login(get_user_model().objects.create_user("nobody3", password="pw", is_staff=True))
        self.assertEqual(self.client.get(reverse("storms")).status_code, 403)
        self.assertEqual(self.client.post(reverse("storm_prepare"), {"event": [str(self.e.pk)]}).status_code, 403)
