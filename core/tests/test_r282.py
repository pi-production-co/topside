"""Tests: closing out old imported jobs, the trimmed Needs attention list, and the job page folding away empty cards."""
# ruff: noqa
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from .. import closeout, dashboard as dash
from ..models import Contact, Invoice, InvoiceLine, Job, JobStageHistory, Payment, ScheduleEntry, StageDefinition
from .common import PipelineTestBase


def ago(days):
    return timezone.now() - timedelta(days=days)


class CloseoutTests(PipelineTestBase):
    def old(self, stage="estimate", name="Pat", days=200, **kw):
        j = self.job(stage, name=name, hcp_id=kw.pop("hcp_id", "hcp_1"), **kw)
        # a new job is named after today by default; imported ones carry Housecall Pro's own (old) name
        Job.objects.filter(pk=j.pk).update(created_at=ago(days), name=f"Repair {ago(days):%Y.%m.%d}")
        j.refresh_from_db()
        return j

    def ids(self):
        return {r["job"].pk for r in closeout.find()["rows"]}

    def test_old_quiet_imported_job_qualifies(self):
        j = self.old()
        self.assertIn(j.pk, self.ids())

    def test_job_not_from_the_import_is_left_alone(self):
        j = self.old(hcp_id="")
        self.assertNotIn(j.pk, self.ids())

    def test_finished_stages_are_not_listed(self):
        for i, st in enumerate(("paid", "lost")):
            self.old(st, name=f"N{i}", hcp_id=f"h{i}")
        self.assertEqual(self.ids(), set())

    def test_recent_import_is_not_old_yet(self):
        j = self.old(days=10)
        self.assertNotIn(j.pk, self.ids())
        self.assertEqual(closeout.find()["kept_recent"], 1)

    def test_date_in_the_name_counts_as_activity(self):
        recent = (timezone.localdate() - timedelta(days=20)).strftime("%Y.%m.%d")
        j = self.old(name="Quinn")
        Job.objects.filter(pk=j.pk).update(name=f"Repair {recent}")
        self.assertNotIn(j.pk, self.ids())
        Job.objects.filter(pk=j.pk).update(name="Repair 2024.02.03")
        self.assertIn(j.pk, self.ids())

    def test_upcoming_visit_keeps_it_open(self):
        j = self.old()
        ScheduleEntry.objects.create(job=j, kind="work", starts_at=timezone.now() + timedelta(days=3), ends_at=timezone.now() + timedelta(days=3, hours=2), status="planned")
        self.assertNotIn(j.pk, self.ids())
        self.assertEqual(closeout.find()["kept_upcoming"], 1)

    def test_recent_visit_keeps_it_open(self):
        j = self.old()
        ScheduleEntry.objects.create(job=j, kind="work", starts_at=ago(10), ends_at=ago(10) + timedelta(hours=2), status="done")
        self.assertNotIn(j.pk, self.ids())

    def test_money_owed_keeps_it_open_and_paid_up_does_not(self):
        j = self.old()
        inv = Invoice.objects.create(job=j, status="sent")
        InvoiceLine.objects.create(invoice=inv, description="Roof", quantity=1, unit_price_cents=100000)
        self.assertNotIn(j.pk, self.ids())
        self.assertEqual(closeout.find()["kept_owed"], 1)
        Payment.objects.create(invoice=inv, method="check", amount_cents=100000, received_at=timezone.localdate() - timedelta(days=150))
        self.assertIn(j.pk, self.ids())

    def test_close_out_moves_jobs_and_logs_history(self):
        j = self.old()
        n = closeout.close_out([j.pk], user=self.boss)
        self.assertEqual(n, 1)
        j.refresh_from_db()
        self.assertEqual(j.stage.key, "closed_out")
        self.assertTrue(JobStageHistory.objects.filter(job=j, to_stage__key="closed_out", changed_by=self.boss).exists())
        self.assertNotIn(j.pk, self.ids())

    def test_close_out_ignores_jobs_that_no_longer_qualify(self):
        j = self.old(days=5)
        self.assertEqual(closeout.close_out([j.pk]), 0)
        j.refresh_from_db()
        self.assertEqual(j.stage.key, "estimate")

    def test_closed_out_is_a_finished_stage_everywhere(self):
        from .. import pipeline, job_status, customers, directory, deliveries
        self.assertIn("closed_out", pipeline.CLOSED_KEYS)
        self.assertIn("closed_out", job_status.CLOSED_KEYS)
        self.assertIn("closed_out", customers.CLOSED_STAGE_KEYS)
        self.assertIn("closed_out", directory.CLOSED_STAGE_KEYS)
        self.assertIn("closed_out", deliveries.CLOSED_STAGES)

    def test_page_lists_and_posts(self):
        self.client.force_login(self.boss)
        j = self.old()
        resp = self.client.get(reverse("closeout"))
        self.assertContains(resp, "Close out old imported jobs")
        self.assertContains(resp, f'value="{j.pk}"')
        resp = self.client.post(reverse("closeout"), {"job": [j.pk]}, follow=True)
        self.assertContains(resp, "Closed out 1 job")
        j.refresh_from_db()
        self.assertEqual(j.stage.key, "closed_out")

    def test_page_needs_owner_permission(self):
        u = get_user_model().objects.create_user("clerk", "c@x.com", "pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("closeout")).status_code, 403)
        self.assertEqual(self.client.post(reverse("closeout"), {"job": [1]}).status_code, 403)


class DashboardNewCountTests(PipelineTestBase):
    def test_imported_records_are_not_new(self):
        today = timezone.localdate()
        j = self.job("lead", hcp_id="h1")
        j2 = self.job("lead", name="Sam Real")
        c = Contact.objects.get(name="Pat Customer")
        Contact.objects.filter(pk=c.pk).update(hcp_id="hc1")
        self.assertEqual(dash._count_created(Job, today, today), 1)
        self.assertEqual(dash._count_created(Contact, today, today), 1)


class NeedsAttentionTrimTests(PipelineTestBase):
    def test_only_three_up_front_with_show_all(self):
        from django.template.loader import render_to_string
        needs = [{"key": f"k{i}", "level": "warn", "count": i + 1, "text": f"thing {i}", "url": "/x/", "names": ""} for i in range(6)]
        needs[0]["count"] = 1234
        # The template needs the whole dashboard context, so go through the page with the list patched in.
        from unittest import mock
        self.client.force_login(self.boss)
        with mock.patch("core.attention.build_attention", return_value=needs):
            page = self.client.get(reverse("admin:index")).content.decode()
        self.assertIn("Show all (6)", page)
        head, _, rest = page.partition("Show all (6)")
        self.assertEqual(head.count('data-need="'), 3)
        self.assertEqual(rest.count('data-need="'), 3)
        self.assertIn("99+", page)
        self.assertNotIn(">1234<", page)

    def test_three_or_fewer_has_no_show_all(self):
        from unittest import mock
        needs = [{"key": f"k{i}", "level": "warn", "count": 2, "text": f"thing {i}", "url": "/x/", "names": ""} for i in range(3)]
        self.client.force_login(self.boss)
        with mock.patch("core.attention.build_attention", return_value=needs):
            page = self.client.get(reverse("admin:index")).content.decode()
        self.assertNotIn("Show all", page)
        self.assertEqual(page.count('data-need="'), 3)


class JobPageTests(PipelineTestBase):
    def test_header_shows_customer_and_empty_cards_are_tagged(self):
        self.client.force_login(self.boss)
        j = self.job("lead")
        page = self.client.get(reverse("job_overview", args=[j.pk])).content.decode()
        self.assertIn('class="jo-sub"', page)
        self.assertIn("Pat Customer", page)
        self.assertIn('id="jo-addmore"', page)
        self.assertIn('class="jo-card jo-empty" id="jo-checklists"', page)
        self.assertIn('class="jo-card jo-empty" id="jo-phases"', page)

    def test_cards_with_content_are_not_tagged(self):
        from ..models import Task
        self.client.force_login(self.boss)
        j = self.job("lead")
        Task.objects.create(job=j, title="Call them")
        page = self.client.get(reverse("job_overview", args=[j.pk])).content.decode()
        self.assertIn('class="jo-card" id="jo-tasks"', page)

    def test_hcp_id_label_is_plain(self):
        self.client.force_login(self.boss)
        j = self.job("lead", hcp_id="job_abc")
        page = self.client.get(reverse("job_overview", args=[j.pk])).content.decode()
        self.assertIn("Imported from", page)
        self.assertIn("job_abc", page)
