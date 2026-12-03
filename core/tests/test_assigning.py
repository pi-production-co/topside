"""Tests (r392): change who is assigned right from a report (one row or ticked rows), and assign many prospects at once from the Prospects list."""
from datetime import date

from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from core.models import Employee, Prospect, Task

from .common import EstimateBase


class ReportDropdown(EstimateBase):
    def setUp(self):
        super().setUp()
        self.sam = Employee.objects.create(name="Sam Reyes", role="sales")
        self.alexa = Employee.objects.create(name="Alexa Moore", role="sales")
        self.gone = Employee.objects.create(name="Old Rep", role="sales", active=False)
        self.p1 = Prospect.objects.create(name="Acme Warehouse", assigned_to=self.sam)
        self.p2 = Prospect.objects.create(name="Benton Storage")
        self.url = reverse("report_builder") + "?subject=prospects&c=name&c=status&c=rep"

    def test_the_assigned_to_column_is_a_dropdown_with_the_current_person_picked(self):
        r = self.client.get(self.url)
        self.assertContains(r, 'class="rb-assign"')
        self.assertContains(r, f'<option value="{self.sam.pk}" selected>Sam Reyes</option>', html=False)
        self.assertNotContains(r, '>Old Rep</option>')
        self.assertContains(r, 'id="rb-bulk-form"')

    def test_a_person_no_longer_active_still_shows_on_their_rows(self):
        self.p2.assigned_to = self.gone
        self.p2.save()
        self.assertContains(self.client.get(self.url), "Old Rep (no longer active)")

    def test_one_row_changes_from_the_dropdown(self):
        r = self.client.post(reverse("report_assign"), {"subject": "prospects", "pk": self.p1.pk, "employee": self.alexa.pk, "one": "1"})
        self.assertEqual(r.json(), {"ok": True, "changed": 1, "name": "Alexa Moore"})
        self.p1.refresh_from_db()
        self.assertEqual(self.p1.assigned_to, self.alexa)

    def test_ticked_rows_are_assigned_together_and_it_goes_back_to_the_report(self):
        r = self.client.post(reverse("report_assign"), {"subject": "prospects", "pk": [self.p1.pk, self.p2.pk], "employee": self.alexa.pk, "next": self.url})
        self.assertRedirects(r, self.url, fetch_redirect_response=False)
        self.assertEqual(set(Prospect.objects.values_list("assigned_to", flat=True)), {self.alexa.pk})

    def test_unassign_and_bad_people_are_refused(self):
        self.client.post(reverse("report_assign"), {"subject": "prospects", "pk": self.p1.pk, "employee": "", "one": "1"})
        self.p1.refresh_from_db()
        self.assertIsNone(self.p1.assigned_to)
        r = self.client.post(reverse("report_assign"), {"subject": "prospects", "pk": self.p2.pk, "employee": self.gone.pk, "one": "1"})
        self.assertEqual(r.status_code, 400)

    def test_tasks_too(self):
        t = Task.objects.create(title="Call back", job=self.job)
        self.assertContains(self.client.get(reverse("report_builder") + "?subject=tasks&c=title&c=rep"), 'class="rb-assign"')
        self.client.post(reverse("report_assign"), {"subject": "tasks", "pk": t.pk, "employee": self.sam.pk, "one": "1"})
        t.refresh_from_db()
        self.assertEqual(t.assigned_to, self.sam)

    def test_only_people_who_may_change_prospects_get_the_dropdown(self):
        u = get_user_model().objects.create_user("viewer", password="pw", is_staff=True)
        u.user_permissions.add(Permission.objects.get(codename="view_prospect", content_type__app_label="core"))
        self.client.force_login(u)
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'class="rb-assign"')
        self.assertContains(r, "Sam Reyes")
        r = self.client.post(reverse("report_assign"), {"subject": "prospects", "pk": self.p1.pk, "employee": self.alexa.pk, "one": "1"})
        self.assertEqual(r.status_code, 403)

    def test_other_subjects_cannot_be_assigned_this_way(self):
        r = self.client.post(reverse("report_assign"), {"subject": "jobs", "pk": self.job.pk, "employee": self.sam.pk})
        self.assertEqual(r.status_code, 403)
        self.assertNotContains(self.client.get(reverse("report_builder") + "?subject=jobs"), 'class="rb-assign"')


class BulkProspectAssign(EstimateBase):
    def setUp(self):
        super().setUp()
        self.sam = Employee.objects.create(name="Sam Reyes", role="sales")
        self.ps = [Prospect.objects.create(name=f"Lead {i}") for i in range(3)]
        self.url = reverse("admin:core_prospect_changelist")

    def test_the_action_asks_who_then_assigns_them_all(self):
        ids = [p.pk for p in self.ps]
        r = self.client.post(self.url, {"action": "assign_to_someone", ACTION_CHECKBOX_NAME: ids})
        self.assertContains(r, "Assign 3 prospects")
        self.assertContains(r, ">Sam Reyes</option>")
        r = self.client.post(self.url, {"action": "assign_to_someone", "assign_apply": "1", "employee": self.sam.pk, ACTION_CHECKBOX_NAME: ids})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Prospect.objects.filter(assigned_to=self.sam).count(), 3)

    def test_the_action_is_listed(self):
        self.assertContains(self.client.get(self.url), "Assign to someone...")


class ReportRowLinks(EstimateBase):
    def test_task_rows_open_the_task_not_a_prospect(self):
        t = Task.objects.create(title="Call back", job=self.job)
        r = self.client.get(reverse("report_builder") + "?subject=tasks&c=title")
        self.assertContains(r, reverse("admin:core_task_change", args=[t.pk]))
        self.assertNotContains(r, reverse("admin:core_prospect_change", args=[t.pk]))

    def test_phase_rows_open_the_job_timeline(self):
        from core.models import JobPhase
        JobPhase.objects.create(job=self.job, name="Tear-off", start_on=date(2026, 12, 7), end_on=date(2026, 12, 8))
        self.assertContains(self.client.get(reverse("report_builder") + "?subject=phases"), reverse("job_timeline", args=[self.job.pk]))
