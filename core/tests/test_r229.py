import json
from email.message import EmailMessage
from unittest import mock

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core import lead_inbox, lead_timeline
from core.models import InboxStatus, LeadEmail, LeadLog, Prospect
from core.tests.common import DashboardBase


def msg(frm="Ann Lee <ann@x.com>", subject="Re: your roof", body="Thursday works.\n\nOn Mon, Oct 1, 2026 at 9:00 AM Co wrote:\n> hello", mid="<m1@x>", **hdr):
    m = EmailMessage()
    m["From"], m["Subject"], m["Message-ID"], m["Date"] = frm, subject, mid, "Mon, 26 Oct 2026 10:00:00 -0500"
    for k, v in hdr.items():
        m[k.replace("_", "-")] = v
    m.set_content(body)
    return m


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class InboxTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.p = Prospect.objects.create(name="Ann Lee", phone="501-555-0101", email="ann@x.com")

    def test_ingest_stores_and_acts(self):
        rec = lead_inbox.from_message(msg())
        self.assertEqual(rec.body, "Thursday works.")
        self.p.refresh_from_db()
        self.assertTrue(self.p.sequence_stopped)
        self.assertEqual(self.p.follow_up_on, timezone.localdate())
        self.assertIn("They emailed: Re: your roof", [e["title"] for e in lead_timeline.build(self.p)])

    def test_ignored(self):
        self.assertIsNone(lead_inbox.from_message(msg(frm="Stranger <who@y.com>")))
        self.assertIsNone(lead_inbox.from_message(msg(mid="<m2>", Auto_Submitted="auto-replied")))
        self.assertIsNone(lead_inbox.from_message(msg(subject="Out of office: back Monday", mid="<m3>")))
        self.assertIsNone(lead_inbox.from_message(msg(frm="mailer-daemon@x.com", mid="<m4>")))
        lead_inbox.from_message(msg(mid="<dup>"))
        self.assertIsNone(lead_inbox.from_message(msg(mid="<dup>")))
        self.assertEqual(LeadEmail.objects.count(), 1)

    def test_poll_with_fake_mailbox(self):
        raw = msg(mid="<p1>").as_bytes()
        conn = mock.Mock()
        conn.search.return_value = ("OK", [b"1"])
        conn.fetch.return_value = ("OK", [(b"1 (BODY[] {10}", raw), b")"])
        with mock.patch.dict("os.environ", {"CRM_IMAP_HOST": "h", "CRM_IMAP_USER": "u", "CRM_IMAP_PASSWORD": "p"}), mock.patch.object(lead_inbox, "_imap", return_value=conn):
            r = lead_inbox.poll()
            self.assertEqual(r, {"found": 1, "error": ""})
            self.assertIsNone(lead_inbox.poll_if_stale())                      # just checked
        self.assertIsNotNone(InboxStatus.current().checked_at)
        with mock.patch.dict("os.environ", {"CRM_IMAP_HOST": "h", "CRM_IMAP_USER": "u", "CRM_IMAP_PASSWORD": "p"}), mock.patch.object(lead_inbox, "_imap", side_effect=OSError("down")):
            self.assertIn("Could not read", lead_inbox.poll()["error"])

    def test_a_reply_two_readers_see_at_once_is_kept_and_announced_once(self):
        """r367: a second mailbox read that passed the first "already have it?" check before the first read saved the message."""
        real = lead_inbox.strip_quote

        def first_reader_saves_it_meanwhile(body):
            LeadEmail.objects.create(prospect=self.p, from_addr="ann@x.com", subject="Re: your roof", body="Thursday works.", message_id="<race>", direction="in")
            return real(body)

        with mock.patch.object(lead_inbox, "strip_quote", first_reader_saves_it_meanwhile), mock.patch.object(lead_inbox, "_tell_team") as told:
            self.assertIsNone(lead_inbox.from_message(msg(mid="<race>")))
        self.assertEqual(LeadEmail.objects.filter(message_id="<race>").count(), 1)
        told.assert_not_called()

    def test_only_one_page_reads_the_mailbox_at_a_time(self):
        """r367: pages opened while a read is going on (or that saw the same stale time) don't start another read of the same mail."""
        st = InboxStatus.current()
        st.checked_at = timezone.now() - timezone.timedelta(days=1)
        st.save()
        reads = []

        def slow_read(now=None):
            reads.append(now)
            self.assertIsNone(lead_inbox.poll_if_stale())                  # someone else opens a lead page mid-read
            return {"found": 0, "error": ""}

        env = {"CRM_IMAP_HOST": "h", "CRM_IMAP_USER": "u", "CRM_IMAP_PASSWORD": "p"}
        with mock.patch.dict("os.environ", env), mock.patch.object(lead_inbox, "poll", side_effect=slow_read):
            lead_inbox.poll_if_stale()
            self.assertEqual(len(reads), 1)
            stale = InboxStatus.objects.get(pk=st.pk)
            stale.checked_at = st.checked_at                                 # a page that read the old time just before the claim
            with mock.patch.object(lead_inbox.InboxStatus, "current", return_value=stale):
                self.assertIsNone(lead_inbox.poll_if_stale())
        self.assertEqual(len(reads), 1)

    def test_webhook(self):
        with mock.patch.dict("os.environ", {"CRM_INBOUND_SECRET": "s3cret"}):
            url = reverse("inbound_email", args=["s3cret"])
            r = self.client.post(url, json.dumps({"from": "ann@x.com", "subject": "Hi", "text": "yes please", "message_id": "<w1>"}), content_type="application/json")
            self.assertEqual(r.json(), {"ok": True, "stored": True})
            r = self.client.post(url, {"from": "Ann <ann@x.com>", "subject": "Hi2", "body-plain": "again", "Message-Id": "<w2>"})
            self.assertTrue(r.json()["stored"])
            self.assertEqual(self.client.post(reverse("inbound_email", args=["wrong"]), {}).status_code, 404)
        self.assertEqual(self.client.post(reverse("inbound_email", args=["s3cret"]), {}).status_code, 404)   # no secret set: closed

    def test_seen_attention_and_reply(self):
        lead_inbox.from_message(msg())
        self.assertEqual(lead_inbox.unseen_count(), 1)
        r = self.client.get(reverse("prospect_timeline", args=[self.p.pk]))
        self.assertContains(r, "lt-reply")
        self.assertContains(r, "Thursday works.")
        self.assertEqual(lead_inbox.unseen_count(), 0)
        with mock.patch.object(lead_inbox.estimates, "email_ready", return_value=True):
            r = self.client.post(reverse("prospect_reply", args=[self.p.pk]), {"subject": "Re: your roof", "body": "See you Thursday"})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["ann@x.com"])
        self.assertTrue(LeadLog.objects.filter(prospect=self.p, outcome="email").exists())
        self.p.refresh_from_db()
        self.assertIsNotNone(self.p.first_contact_at)

    def test_page_and_permission(self):
        self.assertContains(self.client.get(reverse("email_inbox")), "email-inbox")
        self.client.force_login(self.limited_user("view_prospect"))
        self.assertEqual(self.client.get(reverse("email_inbox")).status_code, 403)


class GraphTests(DashboardBase):
    def setUp(self):
        super().setUp()
        from core.models import Employee, MailboxLink
        self.emp = Employee.objects.create(name="Est One", email="est@pi.com", active=True)
        self.link = MailboxLink.objects.create(employee=self.emp, address="est@pi.com")
        self.p = Prospect.objects.create(name="Ann Lee", phone="501-555-0101", email="ann@x.com")

    def fake(self, url, token):
        if "/inbox/" in url:
            return {"value": [{"internetMessageId": "<g1>", "subject": "Question", "from": {"emailAddress": {"address": "ann@x.com"}}, "body": {"contentType": "text", "content": "Can you come Friday?\n> old"},
                               "receivedDateTime": "2026-10-28T14:00:00Z", "isDraft": False},
                              {"internetMessageId": "<g2>", "subject": "News", "from": {"emailAddress": {"address": "spam@z.com"}}, "body": {"contentType": "text", "content": "buy"}, "receivedDateTime": "2026-10-28T14:00:00Z"}]}
        return {"value": [{"internetMessageId": "<g3>", "subject": "Re: Question", "toRecipients": [{"emailAddress": {"address": "Ann@X.com"}}], "ccRecipients": [],
                           "body": {"contentType": "html", "content": "<p>Friday at 9 works</p>"}, "sentDateTime": "2026-10-28T14:30:00Z", "isDraft": False}]}

    def test_sync_in_and_out(self):
        with mock.patch.dict("os.environ", {"CRM_MS_TENANT": "t", "CRM_MS_CLIENT_ID": "c", "CRM_MS_CLIENT_SECRET": "s"}), \
                mock.patch.object(lead_inbox, "_graph_token", return_value="tok"), mock.patch.object(lead_inbox, "_graph_get", side_effect=self.fake):
            r = lead_inbox.poll()
            self.assertEqual(r, {"found": 2, "error": ""})
            self.assertEqual(lead_inbox.poll()["found"], 0)                           # same messages are not stored twice
        rows = {m.direction: m for m in LeadEmail.objects.all()}
        self.assertEqual(rows["in"].body, "Can you come Friday?")
        self.assertEqual(rows["out"].body, "Friday at 9 works")
        self.assertEqual(rows["out"].employee_id, self.emp.pk)
        self.p.refresh_from_db()
        self.assertIsNotNone(self.p.first_contact_at)
        self.assertTrue(self.p.sequence_stopped)
        titles = [e["title"] for e in lead_timeline.build(self.p)]
        self.assertIn("Emailed them: Re: Question", titles)
        self.assertIn("They emailed: Question", titles)
        self.assertEqual(lead_inbox.unseen_count(), 1)                                # only the inbound one

    def test_company_mailbox_reads_inbox_only(self):
        from core.models import MailboxLink
        co = MailboxLink.objects.create(employee=None, address="info@pi.com")
        self.link.enabled = False
        self.link.save()
        calls = []
        def spy(url, token):
            calls.append(url)
            return {"value": []}
        with mock.patch.object(lead_inbox, "_graph_token", return_value="tok"), mock.patch.object(lead_inbox, "_graph_get", side_effect=spy):
            lead_inbox.sync_mailbox(co)
        self.assertTrue(all("/inbox/" in u for u in calls))

    def test_errors_per_mailbox_and_setup(self):
        with mock.patch.dict("os.environ", {"CRM_MS_TENANT": "t", "CRM_MS_CLIENT_ID": "c", "CRM_MS_CLIENT_SECRET": "s"}), \
                mock.patch.object(lead_inbox, "_graph_token", return_value="tok"), mock.patch.object(lead_inbox, "_graph_get", side_effect=lead_inbox.GraphError("nope")):
            r = lead_inbox.poll()
            self.assertIn("nope", r["error"])
            self.link.refresh_from_db()
            self.assertEqual(self.link.last_error, "nope")
            page = self.client.get(reverse("email_inbox"))
            self.assertContains(page, "ei-graph")
            self.assertContains(page, "nope")
            self.client.post(reverse("email_inbox"), {"save_mailboxes": "1", "mailbox": [self.emp.pk]})
        from core.models import MailboxLink
        self.assertTrue(MailboxLink.objects.get(employee=self.emp).enabled)
        self.client.post(reverse("email_inbox"), {"save_mailboxes": "1"})
        self.assertFalse(MailboxLink.objects.get(employee=self.emp).enabled)
