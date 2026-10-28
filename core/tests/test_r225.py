from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from core import leads, lead_dupes, rep_activity
from core.models import CallRecord, Employee, LeadLog, Prospect
from core.tests.common import DashboardBase


class RepActivityTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.ann = Employee.objects.create(name="Ann Rep", user=self.boss, active=True)
        self.bo = Employee.objects.create(name="Bo Rep", active=True)
        self.today = timezone.localdate()
        self.span = (self.today - timedelta(days=30), self.today)

    def test_log_call_writes_structured_row(self):
        p = Prospect.objects.create(name="Lead A", phone="501-555-0101", assigned_to=self.ann)
        leads.log_call(p, self.boss, "appointment", "Thursday")
        leads.log_call(p, self.boss, "voicemail")
        rows = list(LeadLog.objects.filter(prospect=p))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].employee_id, self.ann.pk)

    def test_report(self):
        p = Prospect.objects.create(name="Lead A", phone="501-555-0101", assigned_to=self.ann)
        leads.log_call(p, self.boss, "appointment")
        q = Prospect.objects.create(name="Lead B", phone="501-555-0102", assigned_to=self.bo)
        CallRecord.objects.create(direction="out", employee=self.ann, answered=True, duration_seconds=300)
        CallRecord.objects.create(direction="out", employee=self.ann, answered=False)
        CallRecord.objects.create(direction="in", employee=self.bo, answered=True, duration_seconds=60)
        d = rep_activity.build(*self.span)
        by = {r["name"]: r for r in d["rows"]}
        a = by["Ann Rep"]
        self.assertEqual((a["dials"], a["talk_min"], a["conversations"], a["visits"], a["leads"], a["called"]), (2, 5, 1, 1, 1, 1))
        self.assertEqual(by["Bo Rep"]["dials"], 0)
        self.assertEqual(by["Bo Rep"]["leads"], 1)
        self.assertEqual(d["total"]["leads"], 2)
        self.assertTrue(any(l["key"] == "dials" and l["name"] == "Ann Rep" for l in d["leaders"]))

    def test_sort_and_page(self):
        r = self.client.get(reverse("rep_activity"))
        self.assertContains(r, "rep-activity")
        r = self.client.get(reverse("rep_activity") + "?period=90&sort=dials")
        self.assertEqual(r.status_code, 200)
        self.client.force_login(self.limited_user("view_prospect"))
        self.assertEqual(self.client.get(reverse("rep_activity")).status_code, 403)

    def test_merge_moves_logs(self):
        a = Prospect.objects.create(name="X", phone="501-555-0177")
        b = Prospect.objects.create(name="X2", phone="501-555-0177")
        LeadLog.objects.create(prospect=b, outcome="reached")
        lead_dupes.merge(a.pk, [b.pk])
        self.assertEqual(a.logs.count(), 1)
