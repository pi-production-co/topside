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

    def test_header_search_has_a_visible_and_accessible_label(self):
        self.client.force_login(self.boss)
        page = self.client.get(reverse("jobs_hub")).content.decode()
        self.assertIn('for="ts-hsearch-q"', page)                     # a real <label>, not just a placeholder
        self.assertIn("Find a customer or job", page)
        self.assertIn('aria-label="Find a customer or job. Also matches estimates, invoices and notes."', page)

    def test_sidebar_search_names_its_wider_scope_and_is_keyboard_reachable(self):
        self.client.force_login(self.boss)
        page = self.client.get(reverse("jobs_hub")).content.decode()
        self.assertIn("Find a page or tool", page)                    # distinguishable from the header's own search
        self.assertIn('aria-label="Find a page or tool, or a customer, job, estimate, invoice or note"', page)
        self.assertIn('role="button"', page)
        self.assertIn('tabindex="0"', page)
