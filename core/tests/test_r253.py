"""Tests: ready-to-showcase list, website portfolio, photos on the review page (r252)."""
import io

from django.core.files.base import ContentFile
from django.urls import reverse
from PIL import Image

from .. import marketing, reviews
from ..models import JobFile, MarketingPost, ReviewRequest
from .test_r252 import Base, jpeg


class Ready(Base):
    def test_ready_needs_done_stage_ok_photos_and_no_post(self):
        self.assertEqual(marketing.ready_jobs(), [])          # stage 'complete' but no OK yet
        self.ok()
        self.assertEqual([j.pk for j in marketing.ready_jobs()], [self.j.pk])
        self.post()
        self.assertEqual(marketing.ready_jobs(), [])           # already has a post
        other = self.job("lead", "Not Done", "9 Elm")
        marketing.set_ok(other, True)
        JobFile.objects.create(job=other, kind="photo", file="x.jpg")
        self.assertEqual(marketing.ready_jobs(), [])           # not finished

    def test_home_lists_it(self):
        self.ok()
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("marketing_home")), "Ready to showcase (1)")


class Portfolio(Base):
    def approved(self):
        self.ok()
        return self.post(status="approved", caption_google="Nice roof done.")

    def test_only_approved_switched_on_posts_show(self):
        p = self.approved()
        r = self.client.get(reverse("portfolio_page"))
        self.assertNotContains(r, "Nice roof")
        marketing.publish_web(p)
        r = self.client.get(reverse("portfolio_page"))
        self.assertContains(r, "Nice roof done.")
        self.assertNotContains(r, "Oak St")
        self.assertNotContains(r, "Pat Lee")
        img = self.client.get(reverse("portfolio_image", args=[p.web_token]))
        self.assertEqual((img.status_code, img["Content-Type"]), (200, "image/jpeg"))

    def test_removing_the_ok_pulls_it_down(self):
        p = self.approved()
        marketing.publish_web(p)
        marketing.set_ok(self.j, False)
        self.assertNotContains(self.client.get(reverse("portfolio_page")), "Nice roof")
        self.assertEqual(self.client.get(reverse("portfolio_image", args=[p.web_token])).status_code, 404)

    def test_unpublish_and_draft_cannot_publish(self):
        p = self.approved()
        marketing.publish_web(p)
        marketing.unpublish_web(p)
        self.assertEqual(self.client.get(reverse("portfolio_image", args=[p.web_token])).status_code, 404)
        d = self.post(status="draft")
        with self.assertRaises(marketing.MarketingError):
            marketing.publish_web(d)

    def test_embed_can_be_framed_page_header_ok(self):
        p = self.approved()
        marketing.publish_web(p)
        r = self.client.get(reverse("portfolio_embed"))
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("X-Frame-Options", r.headers)
        self.assertContains(r, "topsidePortfolioHeight")

    def test_publish_from_page_needs_approver(self):
        p = self.approved()
        u = self.limited_user("view_marketingpost", "add_marketingpost", "change_marketingpost", "view_jobfile", "view_job")
        self.client.force_login(u)
        self.client.post(reverse("marketing_post", args=[p.pk]), {"action": "web_on"})
        p.refresh_from_db()
        self.assertFalse(p.on_website)
        self.client.force_login(self.boss)
        self.client.post(reverse("marketing_post", args=[p.pk]), {"action": "web_on", "web_title": "Great job", "web_text": "Words"})
        p.refresh_from_db()
        self.assertEqual((p.on_website, p.web_title), (True, "Great job"))

    def test_settings_shows_embed_code(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("marketing_settings"))
        self.assertContains(r, "&lt;iframe")
        self.assertContains(r, "/portfolio/embed/")


class ReviewPhotos(Base):
    def make_req(self):
        return ReviewRequest.objects.create(job=self.j, status=ReviewRequest.Status.ASKED, token="tok123")

    def test_after_photos_then_review_tag_first(self):
        self.assertEqual([p.pk for p in reviews.photos(self.j)], [self.after.pk])
        t = self.photo("review", (10, 10, 200))
        self.assertEqual([p.pk for p in reviews.photos(self.j)][0], t.pk)

    def test_public_page_shows_and_serves_own_photos(self):
        self.make_req()
        r = self.client.get(reverse("review_public", args=["tok123"]))
        self.assertContains(r, f"/r/tok123/photo/{self.after.pk}/")
        img = self.client.get(reverse("review_photo", args=["tok123", self.after.pk]))
        self.assertEqual(img.status_code, 200)

    def test_cannot_fetch_unselected_or_bad_token(self):
        self.make_req()
        self.assertEqual(self.client.get(reverse("review_photo", args=["tok123", self.before.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("review_photo", args=["nope", self.after.pk])).status_code, 404)
