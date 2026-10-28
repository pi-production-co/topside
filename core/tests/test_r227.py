from django.core import mail
from django.test import override_settings
from django.urls import reverse
from unittest import mock

from core import lead_timeline, snippets
from core.models import Prospect, Snippet
from core.tests.common import DashboardBase


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class SnippetTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.p = Prospect.objects.create(name="Ann Lee", phone="501-555-0101", email="ann@x.com", address="1 Oak St")
        self.em = Snippet.objects.create(name="Hi mail", kind="email", subject="Hello {first_name}", body="Hi {first_name} at {address}, {rep} here. {company}", position=99)

    def test_starters_seeded(self):
        self.assertGreaterEqual(Snippet.objects.filter(position__lt=99).count(), 5)

    def test_render(self):
        subject, body = snippets.render(self.em, self.p, user=self.boss)
        self.assertEqual(subject, "Hello Ann")
        self.assertIn("1 Oak St", body)
        self.assertNotIn("{", body)

    def test_send_and_logged(self):
        with mock.patch.object(snippets.estimates, "email_ready", return_value=True):
            r = self.client.post(reverse("snippet_send", args=[self.p.pk, self.em.pk]))
        self.assertRedirects(r, reverse("prospect_timeline", args=[self.p.pk]))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Unsubscribe", mail.outbox[0].body)
        self.assertEqual(mail.outbox[0].to, ["ann@x.com"])
        self.assertIn("Emailed them", [e["title"] for e in lead_timeline.build(self.p)])

    def test_blocked_when_opted_out_or_not_email(self):
        self.p.email_opt_out = True
        self.p.save()
        with mock.patch.object(snippets.estimates, "email_ready", return_value=True):
            self.client.post(reverse("snippet_send", args=[self.p.pk, self.em.pk]))
        self.assertEqual(len(mail.outbox), 0)
        txt = Snippet.objects.filter(kind="text").first()
        with self.assertRaises(snippets.SnippetError):
            snippets.send_email(txt, self.p, self.boss)

    def test_timeline_shows_snippets_and_page_edits(self):
        self.assertContains(self.client.get(reverse("prospect_timeline", args=[self.p.pk])), "lt-snippets")
        self.client.post(reverse("snippets"), {"action": "save", "name": "New one", "kind": "text", "body": "Hey {first_name}", "active": "on"})
        self.assertTrue(Snippet.objects.filter(name="New one", kind="text").exists())
        s = Snippet.objects.get(name="New one")
        self.client.post(reverse("snippets"), {"action": "delete", "id": s.pk})
        self.assertFalse(Snippet.objects.filter(pk=s.pk).exists())
        self.assertContains(self.client.get(reverse("snippets")), "id=\"snippets\"")
        self.client.force_login(self.limited_user("view_prospect"))
        self.assertEqual(self.client.get(reverse("snippets")).status_code, 403)
