"""Tests: connect a Facebook Page and post approved marketing posts (core/facebook.py)."""
import os
from unittest import mock

from django.urls import reverse

from .. import facebook, marketing
from ..models import FacebookConnection, MarketingPost
from .test_r252 import Base

ENV = {"META_APP_ID": "123", "META_APP_SECRET": "sec"}


class FbBase(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)

    def connect(self):
        facebook.save_page({"id": "999", "name": "P.I. Roofing", "access_token": "pagetok"}, self.boss)

    def approved(self):
        self.ok()
        return self.post(status="approved", caption_facebook="Hello Facebook")


class Connecting(FbBase):
    def test_token_is_encrypted(self):
        self.connect()
        c = FacebookConnection.current()
        self.assertNotIn("pagetok", c.page_token)
        self.assertEqual(facebook.decrypt(c.page_token), "pagetok")

    def test_login_url_and_state(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("facebook_connect"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("client_id=123", r["Location"])
        self.assertIn("pages_manage_posts", r["Location"])
        self.assertTrue(self.client.session["fb_state"])
        self.assertNotIn("sec", r["Location"])

    def test_not_configured_message(self):
        with mock.patch.dict(os.environ, {"META_APP_ID": "", "META_APP_SECRET": ""}):
            self.client.force_login(self.boss)
            r = self.client.get(reverse("facebook_connect"), follow=True)
            self.assertContains(r, "must be added on the server")

    def test_login_for_business_uses_config_id(self):
        with mock.patch.dict(os.environ, {"META_LOGIN_CONFIG_ID": "555"}):
            self.client.force_login(self.boss)
            loc = self.client.get(reverse("facebook_connect"))["Location"]
        self.assertIn("config_id=555", loc)
        self.assertNotIn("scope=", loc)

    def test_callback_rejects_wrong_state(self):
        self.client.force_login(self.boss)
        self.client.get(reverse("facebook_connect"))
        with mock.patch.object(facebook, "_get") as g:
            r = self.client.get(reverse("facebook_callback"), {"code": "c", "state": "wrong"}, follow=True)
        g.assert_not_called()
        self.assertContains(r, "could not be checked")

    def test_callback_single_page_connects(self):
        self.client.force_login(self.boss)
        self.client.get(reverse("facebook_connect"))
        state = self.client.session["fb_state"]
        replies = [{"access_token": "short"}, {"access_token": "long"}, {"data": [{"id": "999", "name": "P.I. Roofing", "access_token": "pagetok"}]}]
        with mock.patch.object(facebook, "_get", side_effect=replies):
            r = self.client.get(reverse("facebook_callback"), {"code": "c", "state": state}, follow=True)
        self.assertContains(r, "Connected to P.I. Roofing")
        self.assertEqual(facebook.connected().page_id, "999")

    def test_callback_several_pages_lets_you_choose(self):
        self.client.force_login(self.boss)
        self.client.get(reverse("facebook_connect"))
        state = self.client.session["fb_state"]
        pages = {"data": [{"id": "1", "name": "A", "access_token": "ta"}, {"id": "2", "name": "B", "access_token": "tb"}]}
        with mock.patch.object(facebook, "_get", side_effect=[{"access_token": "s"}, {"access_token": "l"}, pages]):
            r = self.client.get(reverse("facebook_callback"), {"code": "c", "state": state})
        self.assertContains(r, "Pick the Facebook Page")
        blob = r.context["blob"]
        with mock.patch.object(facebook, "_get", return_value=pages):
            self.client.post(reverse("facebook_choose"), {"blob": blob, "page": "2"})
        self.assertEqual(facebook.connected().page_name, "B")

    def test_choose_with_forged_blob_fails(self):
        self.client.force_login(self.boss)
        r = self.client.post(reverse("facebook_choose"), {"blob": "junk", "page": "2"}, follow=True)
        self.assertContains(r, "Start again")
        self.assertIsNone(facebook.connected())

    def test_disconnect(self):
        self.connect()
        self.client.force_login(self.boss)
        self.client.post(reverse("facebook_disconnect"))
        self.assertIsNone(facebook.connected())
        self.assertEqual(FacebookConnection.current().page_token, "")

    def test_only_settings_editors_connect(self):
        self.client.force_login(self.limited_user("view_task"))
        self.assertEqual(self.client.get(reverse("facebook_connect")).status_code, 403)


class Publishing(FbBase):
    def test_posts_once_with_caption_and_image(self):
        p = self.approved()
        self.connect()
        with mock.patch.object(facebook, "_post_multipart", return_value={"id": "1", "post_id": "999_555"}) as m:
            self.assertEqual(facebook.publish(p, self.boss), "999_555")
        path, fields, name, data = m.call_args.args
        self.assertEqual(path, "/999/photos")
        self.assertEqual((fields["message"], fields["access_token"]), ("Hello Facebook", "pagetok"))
        self.assertTrue(data.startswith(b"\xff\xd8"))
        p.refresh_from_db()
        self.assertEqual(p.facebook_post_id, "999_555")
        with self.assertRaises(facebook.FacebookError):
            facebook.publish(p, self.boss)

    def test_refuses_unapproved_no_ok_no_connection_or_non_approver(self):
        self.ok()
        d = self.post(status="draft", caption_facebook="x")
        self.connect()
        with self.assertRaises(facebook.FacebookError):
            facebook.publish(d, self.boss)
        p = self.post(status="approved", caption_facebook="x")
        u = self.limited_user("view_marketingpost", "add_marketingpost")
        with self.assertRaises(facebook.FacebookError):
            facebook.publish(p, u)
        marketing.set_ok(self.j, False)
        with self.assertRaises(facebook.FacebookError):
            facebook.publish(p, self.boss)
        marketing.set_ok(self.j, True)
        facebook.disconnect()
        with self.assertRaises(facebook.FacebookError):
            facebook.publish(p, self.boss)

    def test_error_is_saved_and_expired_token_flags_reconnect(self):
        p = self.approved()
        self.connect()
        err = facebook.FacebookError(facebook._explain({"code": 190}, 400))
        with mock.patch.object(facebook, "_post_multipart", side_effect=err):
            with self.assertRaises(facebook.FacebookError):
                facebook.publish(p, self.boss)
        p.refresh_from_db()
        self.assertIn("expired", p.facebook_error)
        self.assertEqual(FacebookConnection.current().status, "reconnect")
        self.assertIsNone(facebook.connected())

    def test_button_on_page(self):
        p = self.approved()
        self.connect()
        self.client.force_login(self.boss)
        url = reverse("marketing_post", args=[p.pk])
        self.assertContains(self.client.get(url), "Post to Facebook")
        with mock.patch.object(facebook, "_post_multipart", return_value={"post_id": "9_9"}):
            r = self.client.post(url, {"action": "facebook"}, follow=True)
        self.assertContains(r, "Posted on Facebook")
        self.assertContains(r, "Open on Facebook")
        self.assertNotContains(r, "Post to Facebook</button>")

    def test_builder_without_approval_right_cannot_post(self):
        p = self.approved()
        self.connect()
        u = self.limited_user("view_marketingpost", "add_marketingpost", "change_marketingpost", "view_jobfile", "view_job")
        self.client.force_login(u)
        self.assertNotContains(self.client.get(reverse("marketing_post", args=[p.pk])), "Post to Facebook")
        with mock.patch.object(facebook, "_post_multipart") as m:
            self.client.post(reverse("marketing_post", args=[p.pk]), {"action": "facebook"})
        m.assert_not_called()


class NoPages(FbBase):
    def _run(self, perms, granular=None):
        self.client.force_login(self.boss)
        self.client.get(reverse("facebook_connect"))
        state = self.client.session["fb_state"]
        def fake(path, params):
            if path == "/oauth/access_token":
                return {"access_token": "t"}
            if path == "/me/permissions":
                return {"data": perms}
            if path == "/debug_token":
                return {"data": {"granular_scopes": granular or []}}
            return {"data": []}
        with mock.patch.object(facebook, "_get", side_effect=fake):
            return self.client.get(reverse("facebook_callback"), {"code": "c", "state": state}, follow=True)

    def test_message_names_missing_permissions(self):
        r = self._run([{"permission": "public_profile", "status": "granted"}, {"permission": "pages_show_list", "status": "declined"}])
        self.assertContains(r, "Not allowed: pages_manage_posts, pages_read_engagement, pages_show_list")
        self.assertContains(r, "public_profile")

    def test_message_when_all_granted_but_no_page(self):
        r = self._run([{"permission": p, "status": "granted"} for p in ("pages_show_list", "pages_manage_posts", "pages_read_engagement")])
        self.assertContains(r, "no Page was ticked")

    def test_ticked_pages_but_no_key_explains_partial_access(self):
        full = [{"permission": p, "status": "granted"} for p in ("pages_show_list", "pages_manage_posts", "pages_read_engagement")]
        r = self._run(full, granular=[{"scope": "pages_manage_posts", "target_ids": ["777"]}])
        self.assertContains(r, "partial access")


class Fallbacks(FbBase):
    def _token(self, routes):
        def fake(path, params):
            if path in routes:
                v = routes[path]
                if isinstance(v, Exception):
                    raise v
                return v
            return {"data": []}
        return mock.patch.object(facebook, "_get", side_effect=fake)

    def test_uses_pages_ticked_in_the_window_when_list_is_empty(self):
        routes = {"/debug_token": {"data": {"granular_scopes": [{"scope": "pages_show_list", "target_ids": ["42"]}]}},
                  "/42": {"id": "42", "name": "P.I. Roofing", "access_token": "pt"}}
        with self._token(routes):
            pages = facebook.pages_for("u")
        self.assertEqual([(p["id"], p["name"]) for p in pages], [("42", "P.I. Roofing")])

    def test_falls_back_to_business_portfolio_pages(self):
        routes = {"/me/businesses": {"data": [{"id": "b1", "name": "PI"}]},
                  "/b1/owned_pages": {"data": [{"id": "5", "name": "Page", "access_token": "pt"}]}}
        with self._token(routes):
            pages = facebook.pages_for("u")
        self.assertEqual([p["id"] for p in pages], ["5"])

    def test_normal_list_wins(self):
        routes = {"/me/accounts": {"data": [{"id": "1", "name": "A", "access_token": "x"}]}}
        with self._token(routes):
            self.assertEqual(len(facebook.pages_for("u")), 1)
