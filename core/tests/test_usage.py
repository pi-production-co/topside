"""Tests: the page usage counter (core/usage.py) and its report page (Setup > Page usage)."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import usage
from ..models import Employee, PageUse
from .common import DashboardBase


def uses(page=None):
    qs = PageUse.objects.all()
    return qs.filter(page=page) if page else qs


@override_settings(USAGE_TRACKING=True)
class Counting(DashboardBase):
    def test_a_page_opening_is_counted_once_per_visit_per_person_per_day(self):
        self.client.get(reverse("dashboard"))
        self.client.get(reverse("dashboard"))
        row = uses("dashboard").get()
        self.assertEqual((row.user_id, row.views, row.day), (self.boss.pk, 2, timezone.localdate()))
        other = get_user_model().objects.create_superuser("other", "o@example.com", "pw")
        self.client.force_login(other)
        self.client.get(reverse("dashboard"))
        self.assertEqual(uses("dashboard").count(), 2)

    def test_admin_lists_are_counted_under_their_page_name(self):
        self.client.get(reverse("admin:core_job_changelist"))
        self.assertTrue(uses("core_job_changelist").exists())

    def test_things_that_are_not_a_person_opening_a_page_are_not_counted(self):
        self.client.post(reverse("dashboard"))                                              # not a GET
        self.client.get("/app/definitely-not-a-page/")                                      # not found
        self.client.get("/static/core/admin_fixes.css")                                     # a file, not a page
        self.client.get(reverse("dashboard"), HTTP_X_REQUESTED_WITH="XMLHttpRequest")       # a background call
        self.client.logout()
        self.client.get(reverse("dashboard"))                                               # nobody signed in
        self.client.get("/app/login/")
        self.assertFalse(PageUse.objects.exists())

    def test_the_landing_page_outside_the_app_is_not_counted(self):
        self.client.get("/")
        self.assertFalse(PageUse.objects.exists())

    def test_a_counting_failure_never_stops_the_page(self):
        with self.assertLogs("core.usage", level="WARNING"), mock.patch.object(PageUse.objects, "filter", side_effect=RuntimeError("database trouble")):
            r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 200)

    @override_settings(USAGE_TRACKING=False)
    def test_nothing_is_counted_when_counting_is_off(self):
        self.client.get(reverse("dashboard"))
        self.assertFalse(PageUse.objects.exists())

    def test_old_rows_are_pruned(self):
        old = timezone.localdate() - timedelta(days=usage.RETAIN_DAYS + 5)
        PageUse.objects.create(day=old, page="dashboard", user=self.boss, views=3)
        PageUse.objects.create(day=timezone.localdate(), page="dashboard", user=self.boss, views=1)
        self.assertEqual(usage.prune(), 1)
        self.assertEqual(PageUse.objects.count(), 1)


class Report(DashboardBase):
    def make(self, name, role, **kw):
        user = get_user_model().objects.create_user(name, password="pw", is_staff=True)
        Employee.objects.create(name=name.title(), role=role, user=user)
        return user

    def test_totals_people_and_who_uses_what(self):
        today = timezone.localdate()
        sales, office = self.make("sally", "sales"), self.make("olive", "office")
        PageUse.objects.create(day=today, page="pipeline_board", user=sales, views=5)
        PageUse.objects.create(day=today - timedelta(days=2), page="pipeline_board", user=office, views=2)
        PageUse.objects.create(day=today, page="stuck_jobs", user=office, views=1)
        PageUse.objects.create(day=today - timedelta(days=60), page="gantt", user=office, views=9)        # outside 30 days
        data = usage.report(30)
        by_page = {r["page"]: r for r in data["rows"]}
        self.assertEqual(set(by_page), {"pipeline_board", "stuck_jobs"})
        self.assertEqual((by_page["pipeline_board"]["views"], by_page["pipeline_board"]["people"]), (7, 2))
        self.assertEqual(by_page["pipeline_board"]["title"], "Pipeline")
        self.assertIn("Sales 5", by_page["pipeline_board"]["used_by"])
        self.assertIn("Office 2", by_page["pipeline_board"]["used_by"])
        self.assertEqual((data["views"], data["pages"], data["people"]), (8, 2, 2))
        self.assertEqual(usage.report(90)["pages"], 3)                                              # the 60-day-old view counts in a longer window

    def test_menu_pages_nobody_opened_are_listed(self):
        PageUse.objects.create(day=timezone.localdate(), page="pipeline_board", user=self.boss, views=1)
        never = {r["title"] for r in usage.report(30)["never"]}
        self.assertNotIn("Pipeline", never)
        self.assertIn("Stuck and waiting", never)

    def test_it_says_when_counting_started_inside_the_period(self):
        self.assertTrue(usage.report(30)["empty"])
        PageUse.objects.create(day=timezone.localdate() - timedelta(days=3), page="dashboard", user=self.boss, views=1)
        data = usage.report(30)
        self.assertTrue(data["partial"])
        self.assertFalse(usage.report(2)["partial"])

    def test_pages_missing_from_the_menu_get_a_readable_name(self):
        self.assertEqual(usage.pretty("core_job_changelist"), "Job: list")
        self.assertEqual(usage.pretty("core_estimate_change"), "Estimate: open one")
        self.assertEqual(usage.pretty("two_step"), "Two step")


class ReportPage(DashboardBase):
    def test_the_owner_sees_it_and_it_is_a_card_on_the_setup_hub(self):
        PageUse.objects.create(day=timezone.localdate(), page="pipeline_board", user=self.boss, views=4)
        r = self.client.get(reverse("usage"))
        self.assertContains(r, "Page usage")
        self.assertContains(r, "Pipeline")
        self.assertContains(r, "usage-never")
        self.assertContains(self.client.get(reverse("setup_hub")), reverse("usage"))

    def test_an_office_login_is_refused(self):
        self.limited_user("view_job")
        self.assertEqual(self.client.get(reverse("usage")).status_code, 403)

    def test_csv_download_and_a_bad_period(self):
        PageUse.objects.create(day=timezone.localdate(), page="pipeline_board", user=self.boss, views=4)
        r = self.client.get(reverse("usage") + "?days=90&format=csv")
        self.assertEqual(r["Content-Type"], "text/csv")
        body = r.content.decode()
        self.assertIn("Pipeline", body.split("\n")[1])
        self.assertIn("not opened", body)
        self.assertEqual(self.client.get(reverse("usage") + "?days=banana").status_code, 200)
