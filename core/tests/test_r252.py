"""Tests: Marketing posts, Phase 1 (core/marketing.py, core/marketing_views.py)."""
import io
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.urls import reverse
from PIL import Image

from .. import marketing, roles
from ..models import Employee, JobFile, MarketingPost, MarketingSettings
from .common import DashboardBase


def jpeg(color=(200, 50, 50), size=(600, 400)):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, "JPEG")
    return b.getvalue()


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        self.j = self.job("complete", "Pat Lee", "12 Oak St")
        self.j.work_type = "reroof"
        self.j.save()
        self.before = self.photo("before", (180, 60, 60))
        self.after = self.photo("after", (60, 160, 60))

    def photo(self, tags, color):
        f = JobFile(job=self.j, kind="photo", tags=tags)
        f.file.save("p.jpg", ContentFile(jpeg(color)), save=False)
        f.save()
        return f

    def ok(self):
        marketing.set_ok(self.j, True, self.boss)

    def post(self, **kw):
        d = dict(job=self.j, photo_ids=f"{self.before.pk},{self.after.pk}", layout="before_after")
        d.update(kw)
        return MarketingPost.objects.create(created_by=self.boss, **d)


class Engine(Base):
    def test_no_ok_no_image_or_captions(self):
        p = self.post()
        with self.assertRaises(marketing.MarketingError):
            marketing.render(p)
        with self.assertRaises(marketing.MarketingError):
            marketing.suggest_captions(p)

    def test_render_layouts_and_sizes(self):
        self.ok()
        for layout, shape, size in (("single", "square", (1080, 1080)), ("before_after", "wide", (1200, 628)), ("before_after", "portrait", (1080, 1350)), ("grid", "square", (1080, 1080))):
            data = marketing.render(self.post(layout=layout, shape=shape))
            self.assertEqual(Image.open(io.BytesIO(data)).size, size)

    def test_blur_changes_pixels(self):
        self.ok()
        busy = JobFile(job=self.j, kind="photo")
        im = Image.new("RGB", (400, 400))
        im.putdata([((x * 7) % 255, (x * 13) % 255, 0) for x in range(400 * 400)])
        b = io.BytesIO(); im.save(b, "PNG")
        busy.file.save("b.png", ContentFile(b.getvalue()), save=False); busy.save()
        plain = marketing.render(self.post(layout="single", photo_ids=str(busy.pk)))
        blurred = marketing.render(self.post(layout="single", photo_ids=str(busy.pk), blurs='{"%d": [0, 0, 50, 50]}' % busy.pk))
        self.assertNotEqual(plain, blurred)

    def test_removing_ok_stops_an_approved_post(self):
        self.ok()
        p = self.post(status="approved")
        marketing.render(p)
        marketing.set_ok(self.j, False)
        with self.assertRaises(marketing.MarketingError):
            marketing.render(p)

    def test_template_captions_use_city_not_street_or_name(self):
        self.ok()
        self.j.site.city = "Little Rock"; self.j.site.save()
        ms = MarketingSettings.current(); ms.hashtags = "#roofing"; ms.area = "Central Arkansas"; ms.save()
        caps, used = marketing.suggest_captions(self.post())
        self.assertFalse(used)
        for text in caps.values():
            self.assertNotIn("Oak St", text)
            self.assertNotIn("Pat", text)
        self.assertIn("Little Rock", caps["facebook"])
        self.assertIn("roof replacement", caps["facebook"])

    def test_ai_captions_parsed_and_fallback(self):
        self.ok()
        reply = "FACEBOOK:\nFB text\nINSTAGRAM:\nIG text\nGOOGLE:\nG text"
        with mock.patch("core.ai_assist.enabled", return_value=True), mock.patch("core.voice.chat", return_value=reply):
            caps, used = marketing.suggest_captions(self.post())
        self.assertTrue(used)
        self.assertEqual((caps["facebook"], caps["google"]), ("FB text", "G text"))
        with mock.patch("core.ai_assist.enabled", return_value=True), mock.patch("core.voice.chat", side_effect=marketing.voice.VoiceError("x")):
            caps, used = marketing.suggest_captions(self.post())
        self.assertFalse(used)

    def test_suggest_pair_from_tags(self):
        self.assertEqual(marketing.suggest_pair(self.j), (self.before.pk, self.after.pk))

    def test_approval_flow_and_edit_resets(self):
        self.ok()
        p = self.post(caption_facebook="hello")
        marketing.submit(p, self.boss)
        self.assertEqual(p.status, "waiting")
        marketing.review(p, self.boss, True)
        self.assertEqual(p.status, "approved")
        marketing.save_choices(p, photo_ids=[self.after.pk], layout="single", shape="square", logo=True, blurs={})
        self.assertEqual((p.status, p.reviewed_by), ("draft", None))

    def test_submit_needs_picture_and_caption(self):
        self.ok()
        with self.assertRaises(marketing.MarketingError):
            marketing.submit(self.post(), self.boss)
        with self.assertRaises(marketing.MarketingError):
            marketing.submit(self.post(photo_ids="", caption_facebook="x"), self.boss)

    def test_only_approvers_review(self):
        self.ok()
        p = self.post(caption_facebook="x")
        marketing.submit(p, self.boss)
        u = self.limited_user("view_marketingpost", "add_marketingpost", "change_marketingpost")
        with self.assertRaises(marketing.MarketingError):
            marketing.review(p, u, True)

    def test_bad_blur_values_ignored(self):
        self.assertEqual(marketing.blurs_of(self.post(blurs="not json")), {})
        self.assertEqual(marketing.blurs_of(self.post(blurs='{"1": [10, 10, 0, 5], "2": ["a"], "3": [90, 90, 50, 50]}')), {"3": [90.0, 90.0, 10.0, 10.0]})


class Roles(Base):
    def test_marketing_role_exists_with_approve(self):
        self.assertIn("marketing", roles.ROLE_TABLE)
        names = {c for _, c in roles.codenames("marketing")}
        self.assertIn("approve_marketingpost", names)
        self.assertIn("view_jobfile", names)
        self.assertNotIn("view_invoice", names)
        self.assertIn("approve_marketingpost", {c for _, c in roles.codenames("owner")})
        self.assertNotIn("approve_marketingpost", {c for _, c in roles.codenames("office")})
        roles.ensure_groups()


class Pages(Base):
    def test_home_shows_jobs_and_ok_buttons(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("marketing_home"))
        self.assertContains(r, "No OK yet")
        self.assertNotContains(r, "New post</button>")
        self.client.post(reverse("marketing_job_ok", args=[self.j.pk]), {"ok": "1"})
        self.j.refresh_from_db()
        self.assertTrue(self.j.photos_ok)
        self.assertContains(self.client.get(reverse("marketing_home")), "New post</button>")

    def test_cannot_start_without_ok(self):
        self.client.force_login(self.boss)
        r = self.client.post(reverse("marketing_new"), {"job": self.j.pk}, follow=True)
        self.assertContains(r, "has not said")
        self.assertEqual(MarketingPost.objects.count(), 0)

    def test_full_flow_through_pages(self):
        self.ok()
        self.client.force_login(self.boss)
        self.client.post(reverse("marketing_new"), {"job": self.j.pk})
        p = MarketingPost.objects.get()
        self.assertEqual(p.photo_ids, f"{self.before.pk},{self.after.pk}")
        url = reverse("marketing_post", args=[p.pk])
        self.assertContains(self.client.get(url), "Pictures from this job")
        r = self.client.post(url, {"action": "suggest", "photo": [self.before.pk, self.after.pk], "layout": "before_after", "shape": "square", "logo": "1"}, follow=True)
        self.assertContains(r, "Captions written")
        p.refresh_from_db()
        self.assertTrue(p.caption_facebook)
        self.client.post(url, {"action": "submit", "photo": [self.after.pk, self.before.pk], "order_%d" % self.after.pk: "1", "order_%d" % self.before.pk: "2",
                               "layout": "before_after", "shape": "square", "caption_facebook": p.caption_facebook})
        p.refresh_from_db()
        self.assertEqual(p.status, "waiting")
        self.assertEqual(p.photo_ids, f"{self.after.pk},{self.before.pk}")
        self.assertEqual(self.client.get(reverse("marketing_image", args=[p.pk]) + "?download=1").status_code, 200)
        self.client.post(url, {"action": "approve"})
        p.refresh_from_db()
        self.assertEqual(p.status, "approved")
        r = self.client.get(reverse("marketing_image", args=[p.pk]) + "?download=1")
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "image/jpeg"))

    def test_builder_without_approve_cannot_approve_or_download_early(self):
        self.ok()
        p = self.post(status="waiting", caption_facebook="x")
        u = self.limited_user("view_marketingpost", "add_marketingpost", "change_marketingpost", "view_jobfile", "view_job")
        self.client.force_login(u)
        self.client.post(reverse("marketing_post", args=[p.pk]), {"action": "approve"})
        p.refresh_from_db()
        self.assertEqual(p.status, "waiting")
        self.assertEqual(self.client.get(reverse("marketing_image", args=[p.pk]) + "?download=1").status_code, 403)
        self.assertEqual(self.client.get(reverse("marketing_image", args=[p.pk])).status_code, 200)

    def test_no_permission_403(self):
        self.client.force_login(self.limited_user("view_task"))
        for name in ("marketing_home", "marketing_settings"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_settings_save(self):
        self.client.force_login(self.boss)
        self.client.post(reverse("marketing_settings"), {"voice": "plain", "area": "Central Arkansas", "hashtags": "#a", "call_to_action": "Call us", "logo_on": "1"})
        ms = MarketingSettings.current()
        self.assertEqual((ms.voice, ms.area, ms.logo_on), ("plain", "Central Arkansas", True))
