"""Tests: the 'Create new' sidebar menu and the estimate find-a-job page (r190)."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from ..models import Contact, Estimate, Job, Property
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
        for label in ("Customer", "Prospect", "Job", "Create estimate", "Invoice", "Change order"):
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

    def test_customer_scoped_picker_never_shows_a_same_named_customers_jobs(self):
        """Two different customers named 'Pat Hayes', each with two sites: scoping by customer id must not mix them up."""
        self.client.force_login(self.boss)
        hayes_a = Contact.objects.create(name="Pat Hayes")
        site_a1 = Property.objects.create(contact=hayes_a, address="12 Oak St")
        site_a2 = Property.objects.create(contact=hayes_a, address="40 Elm Ct")
        job_a1 = Job.objects.create(site=site_a1, primary_contact=hayes_a, job_number="A1001", stage=self.s["lead"])
        job_a2 = Job.objects.create(site=site_a2, primary_contact=hayes_a, job_number="A1002", stage=self.s["lead"])

        hayes_b = Contact.objects.create(name="Pat Hayes")
        site_b1 = Property.objects.create(contact=hayes_b, address="7 Birch Ln")
        job_b1 = Job.objects.create(site=site_b1, primary_contact=hayes_b, job_number="B2001", stage=self.s["lead"])

        r = self.client.get(reverse("estimate_pick_job"), {"customer": hayes_a.pk})
        html = r.content.decode()
        self.assertIn("A1001", html)
        self.assertIn("A1002", html)
        self.assertIn("12 Oak St", html)
        self.assertIn("40 Elm Ct", html)
        self.assertNotIn("B2001", html)
        self.assertNotIn("7 Birch Ln", html)

        # the scope survives a search submission on the same page
        r2 = self.client.get(reverse("estimate_pick_job"), {"customer": hayes_a.pk, "q": "Elm"})
        html2 = r2.content.decode()
        self.assertIn("A1002", html2)
        self.assertNotIn("A1001", html2)
        self.assertNotIn("B2001", html2)

        # the global picker (no customer id) still finds jobs across every customer
        r3 = self.client.get(reverse("estimate_pick_job"), {"q": "Hayes"})
        html3 = r3.content.decode()
        self.assertIn("A1001", html3)
        self.assertIn("B2001", html3)

    def test_customer_scoped_picker_rejects_an_unknown_or_bad_customer_id(self):
        self.client.force_login(self.boss)
        hayes_a = Contact.objects.create(name="Pat Hayes")
        site_a1 = Property.objects.create(contact=hayes_a, address="12 Oak St")
        Job.objects.create(site=site_a1, primary_contact=hayes_a, job_number="A1001", stage=self.s["lead"])

        for bad_id in (hayes_a.pk + 9999, "not-a-number"):
            r = self.client.get(reverse("estimate_pick_job"), {"customer": bad_id})
            html = r.content.decode()
            self.assertIn("could not be found", html)
            self.assertNotIn("A1001", html)         # never falls back to the global list

    def test_customer_page_links_to_the_scoped_picker_when_a_customer_has_several_jobs(self):
        self.client.force_login(self.boss)
        hayes_a = Contact.objects.create(name="Pat Hayes")
        site_a1 = Property.objects.create(contact=hayes_a, address="12 Oak St")
        site_a2 = Property.objects.create(contact=hayes_a, address="40 Elm Ct")
        Job.objects.create(site=site_a1, primary_contact=hayes_a, job_number="A1001", stage=self.s["lead"])
        Job.objects.create(site=site_a2, primary_contact=hayes_a, job_number="A1002", stage=self.s["lead"])

        r = self.client.get(reverse("customer_page", args=[hayes_a.pk]))
        self.assertContains(r, reverse("estimate_pick_job") + f"?customer={hayes_a.pk}")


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


class R194Tests(PhotoBase):
    def setUp(self):
        super().setUp()
        from django.utils import timezone as tz
        from ..models import Invoice, InvoiceLine, Payment, ScheduleEntry
        self.boss = get_user_model().objects.create_superuser("r194boss", "b@x.com", "pw")
        self.client.force_login(self.boss)
        ScheduleEntry.objects.all().delete()
        self.Invoice, self.InvoiceLine, self.Payment, self.ScheduleEntry, self.tz = Invoice, InvoiceLine, Payment, ScheduleEntry, tz

    def book(self, job, days=3, status="planned"):
        from datetime import timedelta
        start = self.tz.now() + timedelta(days=days)
        return self.ScheduleEntry.objects.create(job=job, kind="install", starts_at=start, ends_at=start + timedelta(hours=4), status=status)

    def deposit(self, job, cents=50000, paid=0, status="sent", kind="deposit"):
        inv = self.Invoice.objects.create(job=job, kind=kind, status=status)
        self.InvoiceLine.objects.create(invoice=inv, description="Deposit", quantity=1, unit_price_cents=cents)
        if paid:
            self.Payment.objects.create(invoice=inv, method="check", amount_cents=paid, received_at=self.tz.localdate())
        return inv

    def test_deposit_list(self):
        from .. import job_status as js
        self.book(self.job1)
        self.deposit(self.job1)
        rows = js.deposit_report()
        self.assertEqual([(r["job"], r["balance"]) for r in rows], [(self.job1, 50000)])
        self.assertContains(self.client.get(reverse("stuck_jobs")), "Scheduled, deposit not paid")

    def test_deposit_list_leaves_out_what_does_not_belong(self):
        from .. import job_status as js
        j = self.job1
        self.deposit(j, paid=50000)                                  # paid in full
        self.book(j)
        self.assertEqual(js.deposit_report(), [])
        self.deposit(self.job2, kind="final")                        # not a deposit invoice
        self.book(self.job2)
        self.assertEqual(js.deposit_report(), [])
        inv = self.deposit(j, status="draft")                        # not sent yet
        self.assertEqual(js.deposit_report(), [])
        inv.status = "sent"
        inv.save()
        self.ScheduleEntry.objects.all().delete()                    # no visit ahead
        self.assertEqual(js.deposit_report(), [])
        self.book(j, status="cancelled")                            # a cancelled visit does not count
        self.assertEqual(js.deposit_report(), [])

    def test_part_paid_deposit_shows_the_balance(self):
        from .. import job_status as js
        self.book(self.job1)
        self.deposit(self.job1, cents=50000, paid=20000)
        self.assertEqual(js.deposit_report()[0]["balance"], 30000)

    def test_customer_page_schedule_button(self):
        contact = self.job1.primary_contact
        r = self.client.get(reverse("customer_page", args=[contact.pk]))
        self.assertContains(r, 'id="cp-schedule"')
        self.assertContains(r, reverse("admin:core_scheduleentry_add") + f"?job={self.job1.pk}")

    def test_visit_pick_job_and_permission(self):
        r = self.client.get(reverse("visit_pick_job"), {"q": self.job1.primary_contact.name})
        self.assertContains(r, f"?job={self.job1.pk}")
        u = get_user_model().objects.create_user("nov", "n@x.com", "pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("visit_pick_job")).status_code, 403)
