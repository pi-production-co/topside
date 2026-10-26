"""Tests: the contact form's rate limit counts in the database (the cache is switched off on this site)."""
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .. import rate_limit, text_consent
from ..models import Contact, PublicFormHit


class Base(TestCase):
    def post(self, ip="10.0.0.9", **kw):
        data = {"name": "Pat Lee", "email": "pat@example.com", **kw}
        return self.client.post(reverse("texts_signup"), data, REMOTE_ADDR=ip)


class ContactFormLimit(Base):
    def test_one_connection_is_limited_even_without_the_text_box_ticked(self):
        for n in range(text_consent.IP_LIMIT_PER_HOUR):
            self.assertContains(self.post(email=f"p{n}@example.com"), "texts-done")
        r = self.post(email="more@example.com")
        self.assertContains(r, "a lot of messages from this connection")
        self.assertNotContains(r, "texts-done")
        self.assertFalse(Contact.objects.filter(email="more@example.com").exists())
        self.assertEqual(PublicFormHit.objects.count(), text_consent.IP_LIMIT_PER_HOUR)

    def test_a_different_connection_is_not_blocked(self):
        for n in range(text_consent.IP_LIMIT_PER_HOUR):
            self.post(email=f"p{n}@example.com")
        self.assertContains(self.post(ip="10.0.0.77", email="x@example.com"), "texts-done")

    def test_everyone_together_has_a_cap_too(self):
        with mock.patch.object(text_consent, "OVERALL_LIMIT_PER_HOUR", 3):
            for n in range(3):
                self.assertContains(self.post(ip=f"10.0.1.{n}", email=f"p{n}@example.com"), "texts-done")
            r = self.post(ip="10.0.1.99", email="late@example.com")
        self.assertContains(r, "lot of messages just now")
        self.assertFalse(Contact.objects.filter(email="late@example.com").exists())

    def test_staff_are_not_emailed_for_blocked_attempts(self):
        from ..models import BrandSettings
        BrandSettings.objects.create(company_email="office@acme.test")
        for n in range(text_consent.IP_LIMIT_PER_HOUR + 5):
            self.post(email=f"p{n}@example.com")
        self.assertLessEqual(len(mail.outbox), text_consent.IP_LIMIT_PER_HOUR)

    def test_robot_box_and_bad_input_do_not_use_up_the_limit(self):
        for _ in range(10):
            self.post(website="http://spam")
            self.post(name="")
        self.assertEqual(PublicFormHit.objects.count(), 0)
        self.assertContains(self.post(), "texts-done")

    def test_the_limit_lifts_after_an_hour(self):
        now = timezone.now()
        for _ in range(text_consent.IP_LIMIT_PER_HOUR):
            PublicFormHit.objects.create(form="contact", ip_address="10.0.0.9")
        PublicFormHit.objects.update(created_at=now - timedelta(minutes=61))
        self.assertContains(self.post(), "texts-done")


class HelperTests(TestCase):
    def test_hit_counts_blocks_and_cleans_up_old_rows(self):
        old = PublicFormHit.objects.create(form="contact", ip_address="1.1.1.1")
        PublicFormHit.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=3))
        rate_limit.hit("contact", "1.1.1.1", per_ip=2, overall=10)
        rate_limit.hit("contact", "1.1.1.1", per_ip=2, overall=10)
        with self.assertRaises(rate_limit.Limited) as cm:
            rate_limit.hit("contact", "1.1.1.1", per_ip=2, overall=10)
        self.assertEqual(cm.exception.scope, "ip")
        self.assertEqual(PublicFormHit.objects.count(), 2)              # the old one is gone, the blocked one was not counted

    def test_an_unknown_address_still_counts_toward_the_overall_cap(self):
        rate_limit.hit("contact", None, per_ip=1, overall=2)
        rate_limit.hit("contact", None, per_ip=1, overall=2)
        with self.assertRaises(rate_limit.Limited) as cm:
            rate_limit.hit("contact", None, per_ip=1, overall=2)
        self.assertEqual(cm.exception.scope, "all")

    def test_forms_are_counted_separately(self):
        rate_limit.hit("contact", "2.2.2.2", per_ip=1, overall=1)
        rate_limit.hit("other", "2.2.2.2", per_ip=1, overall=1)
