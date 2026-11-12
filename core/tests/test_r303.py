"""Tests: picking the QuickBooks customer or job by hand (r303)."""
# ruff: noqa
from django.core.exceptions import ValidationError
from django.urls import reverse

from .. import qbd_match
from ..models import QbdMatch
from .test_r286 import MatchBase, cust


class PickByHand(MatchBase):
    def test_customer_then_job_by_typing_part_of_the_name(self):
        cust(1, "Sarah's Test Account"); cust(2, "Sarah's Test Account:Roof test")
        qbd_match.pick("contact", self.c.pk, "sarah's test", self.boss)
        m = QbdMatch.objects.get(contact=self.c)
        self.assertEqual((m.confirmed, m.how), (True, "manual"))
        self.assertEqual(qbd_match.children_of(self.c), ["Roof test"])
        qbd_match.pick("job", self.j.pk, "roof", self.boss)
        self.assertTrue(QbdMatch.objects.get(job=self.j).confirmed)

    def test_job_needs_its_customer_first_and_unknown_names_are_explained(self):
        cust(1, "Sarah's Test Account"); cust(2, "Sarah's Test Account:Roof test"); cust(3, "Sarah's Other")
        with self.assertRaises(ValidationError):
            qbd_match.pick("job", self.j.pk, "roof", self.boss)
        with self.assertRaises(ValidationError):
            qbd_match.pick("contact", self.c.pk, "nothing like it", self.boss)
        with self.assertRaises(ValidationError) as e:
            qbd_match.pick("contact", self.c.pk, "sarah's", self.boss)       # two fit: it lists them instead of guessing
        self.assertIn("Sarah's Other", str(e.exception))

    def test_page_form_matches_and_shows_what_quickbooks_has(self):
        cust(1, "Sarah's Test Account"); cust(2, "Sarah's Test Account:Roof test")
        self.client.force_login(self.boss)
        self.client.post(reverse("qbd_match"), {"action": "pick", "kind": "contact", "id": self.c.pk, "q": "Test Account"})
        r = self.client.get(reverse("qbd_match"))
        self.assertContains(r, "which has these jobs: Roof test")
        self.client.post(reverse("qbd_match"), {"action": "pick", "kind": "job", "id": self.j.pk, "q": "Roof test"})
        self.assertTrue(QbdMatch.objects.get(job=self.j).confirmed)

    def test_a_job_under_a_different_customer_is_pointed_out(self):
        cust(1, "Sarah's Test Account"); cust(2, "Elsewhere Inc"); cust(3, "Elsewhere Inc:Roof test")
        qbd_match.pick("contact", self.c.pk, "sarah's", self.boss)
        with self.assertRaises(ValidationError) as e:
            qbd_match.pick("job", self.j.pk, "roof test", self.boss)
        self.assertIn("Elsewhere Inc:Roof test", str(e.exception))
        self.assertEqual(qbd_match.counts(), {"all": 3, "top": 2, "jobs": 1, "inactive": 0})


class ErrorShown(MatchBase):
    def test_owner_sees_what_broke_instead_of_a_blank_500(self):
        from unittest import mock
        self.client.force_login(self.boss)
        with mock.patch("core.qbd_match.review", side_effect=RuntimeError("boom in review")):
            r = self.client.get(reverse("qbd_match"))
        self.assertEqual(r.status_code, 500)
        self.assertContains(r, "boom in review", status_code=500)
        self.assertContains(r, "Match page hit an error", status_code=500)
