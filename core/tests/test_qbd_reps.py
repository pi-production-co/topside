"""Tests (r395): fill in Estimators from each job's Rep in QuickBooks Desktop. Blanks are filled; differences are listed, never overwritten in bulk."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from core import qbd_reps
from core.models import Employee, Job, QbdMatch, QbdRecord, StageDefinition

from .common import EstimateBase


class RepsBase(EstimateBase):
    def setUp(self):
        super().setUp()
        self.sam = Employee.objects.create(name="Sam Reyes", role="sales")
        self.alexa = Employee.objects.create(name="Alexa Moore", role="sales")
        QbdRecord.objects.create(kind="salesrep", list_id="R1", full_name="SR", detail="Sam Reyes")
        QbdRecord.objects.create(kind="salesrep", list_id="R2", full_name="AM", detail="Alexa  Moore")
        QbdRecord.objects.create(kind="salesrep", list_id="R3", full_name="ZZ", detail="Old Rep")
        QbdRecord.objects.create(kind="customer", list_id="C1", full_name="Customer, Pat", rep="SR")
        rec1 = QbdRecord.objects.create(kind="customer", list_id="C2", full_name="Customer, Pat:Re-roof", parent_name="Customer, Pat")          # no Rep of its own: the customer's
        QbdMatch.objects.create(job=self.job, record=rec1, confirmed=True)
        stage = StageDefinition.objects.get(key="lead")
        self.job2 = Job.objects.create(site=self.job.site, primary_contact=self.contact, stage=stage, sales_rep=self.sam)
        rec2 = QbdRecord.objects.create(kind="customer", list_id="C3", full_name="Customer, Pat:Gutters", parent_name="Customer, Pat", rep="AM")
        QbdMatch.objects.create(job=self.job2, record=rec2, confirmed=True)
        self.job3 = Job.objects.create(site=self.job.site, primary_contact=self.contact, stage=stage)
        rec3 = QbdRecord.objects.create(kind="customer", list_id="C4", full_name="Customer, Pat:Repair", parent_name="Customer, Pat", rep="ZZ")
        QbdMatch.objects.create(job=self.job3, record=rec3, confirmed=True)
        self.job4 = Job.objects.create(site=self.job.site, primary_contact=self.contact, stage=stage)
        rec4 = QbdRecord.objects.create(kind="customer", list_id="C5", full_name="Customer, Pat:Maybe", parent_name="Customer, Pat", rep="AM")
        QbdMatch.objects.create(job=self.job4, record=rec4, confirmed=False)                       # only a suggestion: left alone
        self.url = reverse("qbd_reps")


class Rules(RepsBase):
    def test_same_name_is_suggested_but_nothing_is_tied_until_saved(self):
        reps = {r["initials"]: r for r in qbd_reps.reps()}
        self.assertIsNone(reps["SR"]["employee"])
        self.assertEqual(reps["SR"]["suggestion"], self.sam)
        self.assertEqual(reps["AM"]["suggestion"], self.alexa)                 # spacing doesn't matter
        self.assertIsNone(reps["ZZ"]["suggestion"])

    def test_blanks_fill_and_differences_are_listed(self):
        qbd_reps.save_map({"SR": self.sam.pk, "AM": self.alexa.pk, "ZZ": None})
        jr = qbd_reps.job_reps()
        self.assertEqual([(r["job"], r["employee"]) for r in jr["fill"]], [(self.job, self.sam)])          # the job's customer has the Rep
        self.assertEqual([(r["job"], r["employee"]) for r in jr["differ"]], [(self.job2, self.alexa)])
        self.assertEqual(jr["unknown"], {"ZZ": 1})
        self.assertEqual(qbd_reps.fill_blanks(), 1)
        self.job.refresh_from_db()
        self.job2.refresh_from_db()
        self.assertEqual(self.job.sales_rep, self.sam)
        self.assertEqual(self.job2.sales_rep, self.sam)                        # a difference is never overwritten in bulk
        self.assertEqual(qbd_reps.use_quickbooks(self.job2.pk), self.alexa)
        self.job2.refresh_from_db()
        self.assertEqual(self.job2.sales_rep, self.alexa)
        self.assertIsNone(Job.objects.get(pk=self.job4.pk).sales_rep)          # not a confirmed match

    def test_one_person_per_set_of_initials(self):
        qbd_reps.save_map({"SR": self.sam.pk})
        qbd_reps.save_map({"SR": self.alexa.pk})
        self.assertEqual(list(Employee.objects.filter(qb_rep="SR")), [self.alexa])


class Page(RepsBase):
    def test_owner_maps_then_fills(self):
        r = self.client.get(self.url)
        self.assertContains(r, "Estimators from QuickBooks")
        self.assertContains(r, f'<option value="{self.sam.pk}" selected>Sam Reyes</option>', html=False)
        self.client.post(self.url, {"action": "map", "initials": ["SR", "AM", "ZZ"], "emp_SR": self.sam.pk, "emp_AM": self.alexa.pk, "emp_ZZ": ""})
        r = self.client.get(self.url)
        self.assertContains(r, 'id="qr-fill-btn"')
        self.assertContains(r, 'id="differ-%d"' % self.job2.pk)
        self.assertContains(r, "<b>ZZ</b> (1 job)", html=False)
        self.client.post(self.url, {"action": "fill"})
        self.job.refresh_from_db()
        self.assertEqual(self.job.sales_rep, self.sam)
        self.client.post(self.url, {"action": "use_qb", "job": self.job2.pk})
        self.job2.refresh_from_db()
        self.assertEqual(self.job2.sales_rep, self.alexa)

    def test_linked_from_the_quickbooks_link_page(self):
        self.assertContains(self.client.get(reverse("qbd_link")), reverse("qbd_reps"))

    def test_someone_who_can_only_look_cannot_change_anything(self):
        u = get_user_model().objects.create_user("look", password="pw", is_staff=True)
        u.user_permissions.add(Permission.objects.get(codename="view_qbdjob", content_type__app_label="core"))
        self.client.force_login(u)
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'id="qr-save-map"')
        self.assertEqual(self.client.post(self.url, {"action": "fill"}).status_code, 403)

    def test_waiting_for_quickbooks(self):
        QbdRecord.objects.filter(kind="salesrep").delete()
        self.assertContains(self.client.get(self.url), 'id="qr-waiting"')
