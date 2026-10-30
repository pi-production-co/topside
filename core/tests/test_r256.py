"""Tests: Instagram posting (core/facebook.py publish_instagram, picture link, networks in scheduling)."""
from datetime import timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from .. import facebook, marketing, marketing_schedule as ms
from ..models import FacebookConnection
from .test_r254 import FbBase
from .test_r255 import FRI_9


class Ig(FbBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(facebook, "_get", return_value={"instagram_business_account": {"id": "17841", "username": "piroofing"}})
        p.start(); self.addCleanup(p.stop)
        self.connect()
        s = mock.patch("django.conf.settings.PUBLIC_URL", "https://app.example.test", create=True)
        s.start(); self.addCleanup(s.stop)

    def ready(self):
        self.ok()
        return self.post(status="approved", caption_facebook="fb", caption_instagram="ig words")

    def fake_net(self, calls):
        def post_form(path, data):
            calls.append((path, data))
            return {"id": "C1"} if path.endswith("/media") else {"id": "M1"}
        return post_form

    def test_connect_stores_instagram_account(self):
        c = FacebookConnection.current()
        self.assertEqual((c.instagram_id, c.instagram_name), ("17841", "piroofing"))

    def test_no_instagram_linked(self):
        with mock.patch.object(facebook, "_get", return_value={}):
            self.connect()
        self.assertIsNone(facebook.instagram_ready())

    def test_publish_two_step_with_public_picture_link(self):
        p = self.ready()
        calls = []
        with mock.patch.object(facebook, "_post_form", side_effect=self.fake_net(calls)), \
             mock.patch.object(facebook, "_get", return_value={"status_code": "FINISHED"}):
            self.assertEqual(facebook.publish_instagram(p, self.boss), "M1")
        (path1, d1), (path2, d2) = calls
        self.assertEqual(path1, "/17841/media")
        self.assertEqual(d1["caption"], "ig words")
        self.assertTrue(d1["image_url"].startswith("https://app.example.test/portfolio/ig/"))
        self.assertEqual((path2, d2["creation_id"]), ("/17841/media_publish", "C1"))
        p.refresh_from_db()
        self.assertEqual(p.instagram_post_id, "M1")
        with self.assertRaises(facebook.FacebookError):
            facebook.publish_instagram(p, self.boss)

    def test_picture_link_works_then_expires_or_stops(self):
        p = self.ready()
        url = facebook.image_url(p)
        path = url.replace("https://app.example.test", "")
        r = self.client.get(path)
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "image/jpeg"))
        self.assertEqual(self.client.get(path + "x").status_code, 404)
        marketing.set_ok(self.j, False)
        self.assertEqual(self.client.get(path).status_code, 404)
        marketing.set_ok(self.j, True)
        with mock.patch.object(facebook, "IG_MAX_AGE", -1):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_refuses_without_rights_caption_or_link(self):
        p = self.ready()
        u = self.limited_user("view_marketingpost")
        with self.assertRaises(facebook.FacebookError):
            facebook.publish_instagram(p, u)
        p.caption_instagram = ""; p.save()
        with self.assertRaises(facebook.FacebookError):
            facebook.publish_instagram(p, self.boss)
        with mock.patch.object(facebook, "_get", return_value={}):
            self.connect()
        p.caption_instagram = "x"; p.save()
        with self.assertRaises(facebook.FacebookError):
            facebook.publish_instagram(p, self.boss)

    def test_processing_error_is_saved(self):
        p = self.ready()
        with mock.patch.object(facebook, "_post_form", side_effect=self.fake_net([])), mock.patch.object(facebook, "_get", return_value={"status_code": "ERROR"}):
            with self.assertRaises(facebook.FacebookError):
                facebook.publish_instagram(p, self.boss)
        p.refresh_from_db()
        self.assertIn("could not process", p.instagram_error)

    def test_still_processing_waits_then_gives_up(self):
        p = self.ready()
        with mock.patch.object(facebook, "_post_form", side_effect=self.fake_net([])), mock.patch.object(facebook, "_get", return_value={"status_code": "IN_PROGRESS"}), mock.patch.object(facebook, "_sleep") as sl:
            with self.assertRaises(facebook.FacebookError):
                facebook.publish_instagram(p, self.boss)
        self.assertEqual(sl.call_count, 5)

    def test_post_now_page_posts_ticked_networks(self):
        p = self.ready()
        self.client.force_login(self.boss)
        url = reverse("marketing_post", args=[p.pk])
        self.assertContains(self.client.get(url), "Instagram (@piroofing)")
        with mock.patch.object(facebook, "_post_multipart", return_value={"post_id": "9_9"}), mock.patch.object(facebook, "_post_form", side_effect=self.fake_net([])), \
             mock.patch.object(facebook, "_get", return_value={"status_code": "FINISHED"}):
            r = self.client.post(url, {"action": "post_now", "net": ["facebook", "instagram"]}, follow=True)
        self.assertContains(r, "Posted on Facebook and Instagram")
        p.refresh_from_db()
        self.assertEqual((p.facebook_post_id, p.instagram_post_id), ("9_9", "M1"))

    def test_one_network_failing_does_not_hide_the_other(self):
        p = self.ready()
        self.client.force_login(self.boss)
        with mock.patch.object(facebook, "_post_multipart", return_value={"post_id": "9_9"}), mock.patch.object(facebook, "_post_form", side_effect=facebook.FacebookError("ig down")):
            r = self.client.post(reverse("marketing_post", args=[p.pk]), {"action": "post_now", "net": ["facebook", "instagram"]}, follow=True)
        self.assertContains(r, "Posted on Facebook")
        self.assertContains(r, "ig down")
        p.refresh_from_db()
        self.assertEqual((p.facebook_post_id, p.instagram_post_id), ("9_9", ""))

    def test_schedule_both_networks_and_run(self):
        p = self.ready()
        ms.schedule(p, self.boss, FRI_9 + timedelta(hours=1), now=FRI_9, networks=["facebook", "instagram"])
        p.refresh_from_db()
        self.assertEqual(p.schedule_networks, "facebook,instagram")
        with mock.patch.object(facebook, "_post_multipart", return_value={"post_id": "9_1"}), mock.patch.object(facebook, "_post_form", side_effect=self.fake_net([])), \
             mock.patch.object(facebook, "_get", return_value={"status_code": "FINISHED"}):
            self.assertEqual(ms.run_due(FRI_9 + timedelta(hours=2)), {"posted": 2, "failed": 0})
        p.refresh_from_db()
        self.assertEqual((p.facebook_post_id, p.instagram_post_id, p.scheduled_for), ("9_1", "M1", None))

    def test_scheduled_instagram_failure_recorded_facebook_still_posts(self):
        p = self.ready()
        ms.schedule(p, self.boss, FRI_9 + timedelta(hours=1), now=FRI_9, networks=["facebook", "instagram"])
        with mock.patch.object(facebook, "_post_multipart", return_value={"post_id": "9_1"}), mock.patch.object(facebook, "_post_form", side_effect=facebook.FacebookError("nope")):
            self.assertEqual(ms.run_due(FRI_9 + timedelta(hours=2)), {"posted": 1, "failed": 1})
        p.refresh_from_db()
        self.assertEqual(p.facebook_post_id, "9_1")
        self.assertIn("Scheduled post failed", p.instagram_error)

    def test_cannot_schedule_instagram_when_not_linked(self):
        p = self.ready()
        with mock.patch.object(facebook, "_get", return_value={}):
            self.connect()
        with self.assertRaises(marketing.MarketingError):
            ms.schedule(p, self.boss, FRI_9 + timedelta(hours=1), now=FRI_9, networks=["instagram"])

    def test_settings_shows_instagram_state(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("marketing_settings")), "@piroofing")
