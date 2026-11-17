"""Tests: pulling job costs from QuickBooks (core/qbo_costs.py), with a simulated QuickBooks."""
# ruff: noqa
from datetime import date, datetime, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from .. import qbo_api, qbo_costs
from ..models import Employee, Job, QboConnection, TimeEntry
from .common import PhotoBase

TODAY = date(2026, 11, 5)


def line(amount, cust, label, kind="AccountBasedExpenseLineDetail"):
    ref = {"AccountRef": {"name": label}} if kind.startswith("Account") else {"ItemRef": {"name": label}}
    return {"Amount": amount, "Description": "", kind: {"CustomerRef": {"value": cust}, **ref}}


class CostPull(PhotoBase):
    def setUp(self):
        super().setUp()
        c = QboConnection.current()
        c.status, c.realm_id, c.pull_costs = "connected", "9130", True
        c.save()
        Job.objects.filter(pk=self.job1.pk).update(qbo_id="55")
        self.job1.refresh_from_db()
        self.docs = {
            "Bill": [{"Line": [line(1000.00, "55", "Materials:Shingles"), line(250.50, "55", "Subcontractors"), line(40, "99", "Materials"), line(30, "", "Materials")]}],
            "Purchase": [{"Line": [line(75.25, "55", "Dump fees", "ItemBasedExpenseLineDetail")]}],
            "VendorCredit": [{"Line": [line(100, "55", "Materials")]}],
        }
        self.asked = []

        def qa(entity, where="", order=""):
            self.asked.append((entity, where))
            return self.docs.get(entity, [])
        p = mock.patch.object(qbo_api, "query_all", qa)
        p.start()
        self.addCleanup(p.stop)

    def fresh(self):
        return Job.objects.get(pk=self.job1.pk)

    def test_costs_are_sorted_summed_and_credits_subtract(self):
        r = qbo_costs.pull(TODAY)
        self.assertTrue(r["ok"], r)
        j = self.fresh()
        self.assertEqual(j.qbo_detail["materials"], 90000)         # 1000.00 bill minus 100.00 credit
        self.assertEqual(j.qbo_detail["subs"], 25050)
        self.assertEqual(j.qbo_detail["other"], 7525)
        self.assertEqual(j.qbo_detail["source"], "api")
        self.assertEqual(j.qbo_cost_cents, 90000 + 25050 + 7525)
        self.assertEqual(j.qbo_cost_as_of, TODAY)
        costs = j.qbo_costs(True)
        self.assertEqual((costs["materials"], costs["subs"], costs["other"]), (90000, 25050, 7525))

    def test_other_jobs_and_unfiled_lines_are_ignored(self):
        qbo_costs.pull(TODAY)
        self.assertEqual(self.fresh().qbo_detail["materials"], 90000)         # the 40 on customer 99 and the 30 with no customer are not counted
        self.assertEqual(Job.objects.exclude(pk=self.job1.pk).filter(qbo_cost_cents__isnull=False).count(), 0)

    def test_no_in_house_wages_are_added_from_time_entries(self):                 # pay is kept in QuickBooks payroll; Topside keeps hours only
        emp = Employee.objects.create(name="Lou Laborer", role="laborer")
        start = timezone.now() - timedelta(hours=8)
        TimeEntry.objects.create(employee=emp, job=self.job1, clock_in=start, clock_out=start + timedelta(hours=4), hourly_rate_cents=2000)
        qbo_costs.pull(TODAY)
        j = self.fresh()
        self.assertEqual(j.qbo_detail["labor"], 0)
        self.assertEqual(j.qbo_cost_cents, 90000 + 25050 + 7525)

    def test_a_hand_entered_or_imported_cost_is_left_alone(self):
        Job.objects.filter(pk=self.job1.pk).update(qbo_cost_cents=12345, qbo_detail={"materials": 1})
        r = qbo_costs.pull(TODAY)
        self.assertEqual((r["updated"], r["left_alone"]), (0, 1))
        self.assertEqual(self.fresh().qbo_cost_cents, 12345)

    def test_our_own_earlier_figure_is_refreshed(self):
        qbo_costs.pull(TODAY)
        self.docs["Bill"][0]["Line"].append(line(10, "55", "Materials"))
        r = qbo_costs.pull(TODAY)
        self.assertEqual(r["updated"], 1)
        self.assertEqual(self.fresh().qbo_detail["materials"], 91000)

    def test_unchanged_pull_updates_nothing(self):
        qbo_costs.pull(TODAY)
        self.assertEqual(qbo_costs.pull(TODAY)["updated"], 0)

    def test_failed_pull_changes_nothing_and_says_why(self):
        def boom(*a, **k):
            raise qbo_api.QboError("Rate limited", status=429)
        with mock.patch.object(qbo_api, "query_all", boom):
            r = qbo_costs.pull(TODAY)
        self.assertFalse(r["ok"])
        self.assertIn("Rate limited", QboConnection.current().costs_error)
        self.assertIsNone(self.fresh().qbo_cost_cents)

    def test_nothing_happens_when_not_connected(self):
        QboConnection.objects.update(status="disconnected")
        self.assertFalse(qbo_costs.pull(TODAY)["ok"])
        self.assertEqual(self.asked, [])

    def test_words_decide_the_pieces(self):
        QboConnection.objects.update(cost_materials_words="dump", cost_subs_words="shingles")
        qbo_costs.pull(TODAY)
        d = self.fresh().qbo_detail
        self.assertEqual(d["materials"], 7525)
        self.assertEqual(d["subs"], 100000)                                  # "Materials:Shingles" contains the sub word

    def test_run_auto_waits_for_the_morning_and_runs_once_a_day(self):
        tz = timezone.get_current_timezone()
        early = timezone.make_aware(datetime(2026, 11, 5, 3, 0), tz)
        self.assertFalse(qbo_costs.run_auto(early)["ran"])
        ok = timezone.make_aware(datetime(2026, 11, 5, 6, 0), tz)
        self.assertTrue(qbo_costs.run_auto(ok)["ran"])
        self.assertFalse(qbo_costs.run_auto(ok + timedelta(hours=2))["ran"])
        self.assertTrue(qbo_costs.run_auto(ok + timedelta(hours=24))["ran"])

    def test_run_auto_does_nothing_when_off(self):
        QboConnection.objects.update(pull_costs=False)
        self.assertFalse(qbo_costs.run_auto(timezone.make_aware(datetime(2026, 11, 5, 6, 0)))["ran"])
        self.assertEqual(self.asked, [])

    def test_settings_and_pull_buttons(self):
        boss = get_user_model().objects.create_superuser("cpboss", "c@x.com", "pw")
        self.client.force_login(boss)
        QboConnection.objects.update(pull_costs=False)
        self.client.post(reverse("qbo_cost_settings"), {"pull_costs": "1", "cost_materials_words": "tile, decking ,", "cost_subs_words": ""})
        c = QboConnection.current()
        self.assertTrue(c.pull_costs)
        self.assertEqual(c.cost_materials_words, "tile, decking")
        self.assertIn("subcontract", c.cost_subs_words)                      # blank goes back to the default
        resp = self.client.post(reverse("qbo_pull_costs"), follow=True)
        self.assertContains(resp, "jobs had costs in QuickBooks")
        self.assertEqual(self.client.get(reverse("qbo_pull_costs")).status_code, 405)
        nobody = get_user_model().objects.create_user("cpnone", "n@x.com", "pw", is_staff=True)
        self.client.force_login(nobody)
        self.assertEqual(self.client.post(reverse("qbo_pull_costs")).status_code, 403)
