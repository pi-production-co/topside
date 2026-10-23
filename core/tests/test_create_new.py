"""Tests: the 'Create new' sidebar menu and the estimate find-a-job page (r190)."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from ..models import Estimate
from ..templatetags import newmenu
from .common import PhotoBase


class CreateNewTests(PhotoBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("cnboss", "b@x.com", "pw")

    def test_owner_sees_every_item_in_the_sidebar(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:index"))
        self.assertContains(r, 'id="create-new"')
        for label in ("Customer", "Prospect", "Job", "Estimate", "Invoice", "Change order"):
            self.assertIn(label, [i["label"] for i in newmenu.items_for(self.boss)])
        self.assertContains(r, reverse("estimate_pick_job"))
        self.assertContains(r, reverse("admin:core_contact_add"))

    def test_menu_only_lists_what_the_person_may_create(self):
        u = get_user_model().objects.create_user("limited", "l@x.com", "pw", is_staff=True)
        u.user_permissions.add(Permission.objects.get(codename="add_contact"), Permission.objects.get(codename="view_job"))
        self.assertEqual([i["label"] for i in newmenu.items_for(u)], ["Customer"])
        self.client.force_login(u)
        r = self.client.get(reverse("admin:index"))
        self.assertContains(r, 'id="create-new"')
        self.assertNotContains(r, reverse("estimate_pick_job"))

    def test_no_menu_when_nothing_can_be_created(self):
        u = get_user_model().objects.create_user("viewer", "v@x.com", "pw", is_staff=True)
        u.user_permissions.add(Permission.objects.get(codename="view_job"))
        self.client.force_login(u)
        self.assertNotContains(self.client.get(reverse("admin:index")), 'id="create-new"')

    def test_estimate_pick_job_finds_a_job_and_uses_the_next_version(self):
        self.client.force_login(self.boss)
        Estimate.objects.create(job=self.job1, version=1)
        r = self.client.get(reverse("estimate_pick_job"))
        self.assertContains(r, f"?job={self.job1.pk}&amp;version=2" if "&amp;" in r.content.decode() else f"?job={self.job1.pk}&version=2")
        self.assertContains(self.client.get(reverse("estimate_pick_job"), {"q": "zzzz-none"}), "No jobs match")

    def test_estimate_pick_job_needs_permission(self):
        u = get_user_model().objects.create_user("noadd", "n@x.com", "pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("estimate_pick_job")).status_code, 403)


class SidebarScrollTests(PhotoBase):
    def test_sidebar_remembers_its_scroll_position(self):
        boss = get_user_model().objects.create_superuser("scrollboss", "b@x.com", "pw")
        self.client.force_login(boss)
        r = self.client.get(reverse("admin:index"))
        self.assertContains(r, "topside-sidebar-scroll")
        self.assertContains(r, 'id="nav-sidebar-apps"')


class CustomerRowsTests(PhotoBase):
    def test_rows_with_open_jobs_are_marked(self):
        boss = get_user_model().objects.create_superuser("rowboss", "b@x.com", "pw")
        self.client.force_login(boss)
        r = self.client.get(reverse("customer_directory"))
        self.assertContains(r, "cd-list cd-dir")
        self.assertContains(r, "cd-cust has-open")


class ScheduleDayPanelTests(PhotoBase):
    def test_by_the_hour_blocks_open_the_side_panel(self):
        from datetime import timedelta
        from django.utils import timezone
        from ..models import ScheduleEntry
        boss = get_user_model().objects.create_superuser("dayboss", "b@x.com", "pw")
        self.client.force_login(boss)
        start = timezone.now().replace(hour=15, minute=0, second=0, microsecond=0)
        e = ScheduleEntry.objects.create(job=self.job1, kind="install", starts_at=start, ends_at=start + timedelta(hours=2))
        for mode in ("people", "crews"):
            r = self.client.get(reverse("schedule_day"), {"date": timezone.localdate().isoformat(), "mode": mode})
            self.assertContains(r, f'data-entry="{e.pk}"')
            self.assertContains(r, 'id="sb-panel"')
            self.assertContains(r, reverse("schedule_entry_detail", args=[0]))
            self.assertContains(r, reverse("schedule_status"))
