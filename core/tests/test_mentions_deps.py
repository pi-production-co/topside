"""Tests: @mentions in job notes and task dependencies (r178)."""
# ruff: noqa
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail as djmail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import mentions, task_reminders, tasks as tk
from ..models import Employee, Mention, Note, Task, TaskTemplate, TaskTemplateItem
from .common import PhotoBase

MAIL = override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")


class Base(PhotoBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("mboss", "b@x.com", "pw")
        self.client.force_login(self.boss)
        self.pat = Employee.objects.create(name="Pat Rivers", role="pm", email="pat@example.com", active=True)
        self.pat.user = get_user_model().objects.create_user("pat", password="pw", is_staff=True)
        self.pat.save()
        self.sam = Employee.objects.create(name="Sam Cole", role="sales", active=True)
        self.sam2 = Employee.objects.create(name="Sam Ortiz", role="sales", active=True)


class MentionRules(Base):
    def note(self, body, author=None):
        return Note.objects.create(job=self.job1, author=author or self.boss, body=body)

    def test_full_name_without_space_and_unique_first_name(self):
        self.assertEqual([e.pk for _, e in mentions.find("hi @PatRivers and @pat")], [self.pat.pk])
        self.assertEqual(mentions.find("@Sam please look"), [])                  # two Sams: ambiguous
        self.assertEqual([e.pk for _, e in mentions.find("ask @SamCole")], [self.sam.pk])

    def test_not_in_emails_or_plain_text(self):
        self.assertEqual(mentions.find("write to pat@example.com"), [])
        self.assertEqual(mentions.find("@nobodyhere hello"), [])
        self.assertEqual(mentions.find("no at sign"), [])

    def test_inactive_people_are_not_found(self):
        self.pat.active = False
        self.pat.save()
        self.assertEqual(mentions.find("@Pat"), [])

    def test_note_creates_one_mention_and_edit_does_not_repeat(self):
        n = self.note("@Pat can you check the flashing? @PatRivers")
        self.assertEqual(Mention.objects.filter(note=n, employee=self.pat).count(), 1)
        n.body += " thanks"
        n.save()
        self.assertEqual(Mention.objects.filter(note=n).count(), 1)

    def test_removing_the_mention_drops_unseen_one_but_keeps_seen(self):
        n = self.note("@Pat look")
        n.body = "never mind"
        n.save()
        self.assertEqual(Mention.objects.filter(note=n).count(), 0)
        n2 = self.note("@Pat look again")
        mentions.mark_seen(self.pat)
        n2.body = "no mention now"
        n2.save()
        self.assertEqual(Mention.objects.filter(note=n2).count(), 1)

    def test_mentioning_yourself_does_nothing(self):
        self.boss.employee = Employee.objects.create(name="Boss Man", role="owner", active=True, user=self.boss)
        n = self.note("note to @BossMan")
        self.assertEqual(Mention.objects.filter(note=n).count(), 0)

    @MAIL
    def test_email_sent_when_mail_is_ready(self):
        with mock.patch("core.estimates.email_ready", return_value=True):
            n = self.note("@Pat please call the customer")
        self.assertEqual(len(djmail.outbox), 1)
        self.assertEqual(djmail.outbox[0].to, ["pat@example.com"])
        self.assertIn("please call the customer", djmail.outbox[0].body)
        self.assertIsNotNone(Mention.objects.get(note=n).emailed_at)

    def test_no_email_when_not_set_up_and_note_still_saves(self):
        with mock.patch("core.estimates.email_ready", return_value=False):
            n = self.note("@Pat hi")
        self.assertTrue(Note.objects.filter(pk=n.pk).exists())
        self.assertEqual(Mention.objects.get(note=n).emailed_at, None)

    def test_failing_mail_never_loses_the_note(self):
        with mock.patch("core.estimates.email_ready", return_value=True), mock.patch("core.mentions.send_mail", side_effect=OSError("down")):
            n = self.note("@Pat hi")
        self.assertTrue(Note.objects.filter(pk=n.pk).exists())
        self.assertEqual(Mention.objects.filter(note=n).count(), 1)

    def test_render_escapes_and_highlights(self):
        html = mentions.render_html("<b>x</b> @PatRivers\nline2 @nobody")
        self.assertIn("&lt;b&gt;", html)
        self.assertIn('<span class="mention" title="Pat Rivers">@Pat Rivers</span>', html)
        self.assertIn("<br>", html)
        self.assertIn("@nobody", html)


class MentionPages(Base):
    def test_page_lists_and_got_it(self):
        n = Note.objects.create(job=self.job1, author=self.boss, body="@Pat urgent")
        self.client.force_login(self.pat.user)
        r = self.client.get(reverse("mentions"))
        self.assertContains(r, "urgent")
        self.assertContains(r, "Got it")
        m = Mention.objects.get(note=n)
        self.client.post(reverse("mentions_seen"), {"id": m.pk})
        m.refresh_from_db()
        self.assertIsNotNone(m.seen_at)
        self.assertNotContains(self.client.get(reverse("mentions")), "urgent")
        self.assertContains(self.client.get(reverse("mentions") + "?show=all"), "urgent")

    def test_only_my_mentions_and_needs_employee(self):
        Note.objects.create(job=self.job1, author=self.boss, body="@Pat private")
        self.client.force_login(self.cy_user)
        self.assertNotContains(self.client.get(reverse("mentions")), "private")
        nobody = get_user_model().objects.create_user("nobody", password="pw", is_staff=True)
        self.client.force_login(nobody)
        self.assertEqual(self.client.get(reverse("mentions")).status_code, 403)

    def test_my_day_shows_unseen(self):
        Note.objects.create(job=self.job1, author=self.boss, body="@Pat see my day")
        self.client.force_login(self.pat.user)
        self.assertContains(self.client.get(reverse("myday")), "You were mentioned")

    def test_names_endpoint(self):
        names = [p["t"] for p in self.client.get(reverse("mention_names")).json()["people"]]
        self.assertIn("PatRivers", names)

    def test_job_page_highlights(self):
        Note.objects.create(job=self.job1, author=self.boss, body="@PatRivers check it")
        self.assertContains(self.client.get(reverse("job_overview", args=[self.job1.pk])), 'class="mention"')


class TaskDeps(Base):
    def mk(self, title, **kw):
        return Task.objects.create(title=title, job=self.job1, **kw)

    def test_blocked_task_cannot_finish_until_blocker_done(self):
        a, b = self.mk("Order materials"), self.mk("Schedule install")
        tk.set_blockers(b, [a.pk])
        with self.assertRaises(tk.TaskError):
            tk.set_done(b, self.boss)
        tk.set_done(a, self.boss)
        self.assertEqual([t.pk for t in tk.newly_ready(a)], [b.pk])
        tk.set_done(b, self.boss)
        self.assertIsNotNone(Task.objects.get(pk=b.pk).done_at)

    def test_reopening_blocker_blocks_again(self):
        a, b = self.mk("A"), self.mk("B")
        tk.set_blockers(b, [a.pk])
        tk.set_done(a, self.boss)
        tk.set_done(a, self.boss, done=False)
        self.assertEqual(len(tk.open_blockers(b)), 1)

    def test_rules_same_job_no_self_no_loops(self):
        a, b, c = self.mk("A"), self.mk("B"), self.mk("C")
        other = Task.objects.create(title="Elsewhere", job=self.job2) if hasattr(self, "job2") else Task.objects.create(title="No job")
        with self.assertRaises(tk.TaskError):
            tk.set_blockers(a, [a.pk])
        with self.assertRaises(tk.TaskError):
            tk.set_blockers(a, [other.pk])
        tk.set_blockers(b, [a.pk])
        tk.set_blockers(c, [b.pk])
        with self.assertRaises(tk.TaskError):
            tk.set_blockers(a, [c.pk])                     # a -> c -> b -> a
        with self.assertRaises(tk.TaskError):
            tk.set_blockers(Task.objects.create(title="Loose"), [a.pk])        # no job
        self.assertNotIn(c.pk, [t.pk for t in tk.candidates(a)])

    def test_digest_leaves_out_waiting_tasks(self):
        emp = self.pat
        a = self.mk("First", assigned_to=emp, due_on=timezone.localdate())
        b = self.mk("Second", assigned_to=emp, due_on=timezone.localdate())
        tk.set_blockers(b, [a.pk])
        over, today = task_reminders.lists_for(emp, timezone.localdate())
        self.assertEqual([t.title for t in today], ["First"])
        tk.set_done(a, self.boss)
        over, today = task_reminders.lists_for(emp, timezone.localdate())
        self.assertEqual([t.title for t in today], ["Second"])

    def test_templates_link_items(self):
        from ..models import StageDefinition
        stage = StageDefinition.objects.first()
        tpl = TaskTemplate.objects.create(name="T", stage=stage)
        i1 = TaskTemplateItem.objects.create(template=tpl, title="Order materials")
        i2 = TaskTemplateItem.objects.create(template=tpl, title="Schedule crew", after=i1)
        made = {t.title: t for t in tk.create_from_templates(self.job1, stage)}
        self.assertEqual([t.title for t in made["Schedule crew"].blocked_by.all()], ["Order materials"])
        self.assertFalse(made["Order materials"].blocked_by.exists())

    def test_views(self):
        a, b = self.mk("A"), self.mk("B")
        r = self.client.post(reverse("task_waits", args=[b.pk]), {"wait": [a.pk]}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(b.blocked_by.count(), 1)
        self.assertContains(self.client.get(reverse("task_waits", args=[b.pk])), "Waits for")
        r = self.client.post(reverse("task_done", args=[b.pk]), {"done": "1"}, follow=True)
        self.assertContains(r, "Finish")
        self.assertIsNone(Task.objects.get(pk=b.pk).done_at)
        r = self.client.post(reverse("task_done", args=[a.pk]), {"done": "1"}, follow=True)
        self.assertContains(r, "Now ready to start")
        self.assertContains(self.client.get(reverse("job_overview", args=[self.job1.pk])), "Waits for")

    def test_waits_needs_change_permission(self):
        a = self.mk("A")
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(reverse("task_waits", args=[a.pk])).status_code, 403)
