"""Tests: the always-visible search box in the header, and job results opening the job page."""
# ruff: noqa
from django.urls import reverse

from .common import PipelineTestBase


class HeaderSearchTests(PipelineTestBase):
    def test_box_is_on_pages_and_posts_to_search(self):
        self.client.force_login(self.boss)
        for name in ("admin:index", "jobs_hub"):
            page = self.client.get(reverse(name)).content.decode()
            self.assertIn('id="ts-hsearch"', page, name)
            self.assertIn(f'action="{reverse("search_page")}"', page, name)

    def test_box_is_not_on_the_sign_in_page(self):
        page = self.client.get(reverse("admin:login")).content.decode()
        self.assertNotIn('id="ts-hsearch"', page)

    def test_search_keeps_the_typed_words(self):
        self.client.force_login(self.boss)
        page = self.client.get(reverse("search_page"), {"q": "oak"}).content.decode()
        self.assertIn('value="oak"', page)

    def test_job_result_opens_the_job_page(self):
        self.client.force_login(self.boss)
        j = self.job("lead", name="Zed Zimmer", address="9 Elm St")
        resp = self.client.get(reverse("search_page"), {"q": "zimmer"})
        self.assertContains(resp, reverse("job_overview", args=[j.pk]))
