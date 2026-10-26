"""Tests: predicted vs actual (estimators' close guesses)."""
from datetime import date, timedelta

from django.urls import reverse
from django.utils import timezone

from .. import close_forecast as cf
from ..models import ClosePrediction, Employee, Estimate, EstimateLine, StageDefinition
from .common import DashboardBase


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        self.ann = Employee.objects.create(name="Ann Estimator", role="sales")
        self.bob = Employee.objects.create(name="Bob Estimator", role="sales")
        self.lost = StageDefinition.objects.get_or_create(key="lost", defaults={"label": "Lost", "sort_order": 99})[0]

    def j(self, rep=None, name="P", **kw):
        job = self.job("estimate", name=name, address=f"{name} St")
        job.sales_rep = rep
        job.save()
        return job

    def sold(self, job):
        job.sold_at = date.today()
        job.save()

    def lose(self, job):
        job.stage = self.lost
        job.save()

    def est(self, job, cents=500000, sent=True):
        e = Estimate.objects.create(job=job, version=1, status="sent", sent_at=timezone.now() if sent else None)
        EstimateLine.objects.create(estimate=e, description="Roof", quantity=1, unit_price_cents=cents)
        return e


class RuleTests(Base):
    def test_guess_is_kept_with_history_and_on_the_job(self):
        job = self.j(self.ann)
        cf.set_guess(job, 50, self.boss)
        cf.set_guess(job, "75", self.boss)
        job.refresh_from_db()
        self.assertEqual(job.close_confidence, 75)
        self.assertEqual(list(job.close_predictions.values_list("percent", flat=True)), [50, 75])
        self.assertEqual(job.close_predictions.first().estimator, self.ann)

    def test_bad_values_and_decided_jobs_are_refused(self):
        job = self.j(self.ann)
        for bad in ("x", 33, 100, 0, -5):
            with self.assertRaises(cf.GuessError):
                cf.set_guess(job, bad)
        self.sold(job)
        with self.assertRaises(cf.GuessError):
            cf.set_guess(job, 50)
        other = self.j(self.ann, "Q")
        self.lose(other)
        with self.assertRaises(cf.GuessError):
            cf.set_guess(other, 50)
        self.assertEqual(ClosePrediction.objects.count(), 0)

    def test_clearing_keeps_the_history(self):
        job = self.j(self.ann)
        cf.set_guess(job, 50)
        cf.set_guess(job, None)
        job.refresh_from_db()
        self.assertIsNone(job.close_confidence)
        self.assertEqual(job.close_predictions.count(), 1)


class ReportTests(Base):
    rng = (date.today() - timedelta(days=30), date.today() + timedelta(days=1))

    def test_accuracy_uses_the_first_guess_and_only_decided_jobs(self):
        a1, a2, a3, b1 = self.j(self.ann, "A1"), self.j(self.ann, "A2"), self.j(self.ann, "A3"), self.j(self.bob, "B1")
        cf.set_guess(a1, 75); cf.set_guess(a2, 75); cf.set_guess(a3, 25); cf.set_guess(b1, 90)
        cf.set_guess(a2, 10)                       # changed her mind later: the first guess (75) still counts
        self.sold(a1); self.lose(a2)               # a3 stays open
        self.sold(b1)
        r = cf.report(*self.rng)
        s = r["summary"]
        self.assertEqual((s["n"], s["resolved"], s["sold"], s["open"], s["expected"]), (4, 3, 2, 1, 2.4))
        ann = next(x for x in r["reps"] if x["name"] == "Ann Estimator")
        self.assertEqual((ann["n"], ann["resolved"], ann["sold"], ann["expected"], ann["actual_pct"], ann["expected_pct"]), (3, 2, 1, 1.5, 50, 75))
        b75 = next(b for b in r["buckets"] if b["level"] == 75)
        self.assertEqual((b75["n"], b75["resolved"], b75["sold"], b75["actual_pct"]), (2, 2, 1, 50))

    def test_guesses_outside_the_period_are_left_out(self):
        job = self.j(self.ann)
        cf.set_guess(job, 50)
        ClosePrediction.objects.update(created_at=timezone.now() - timedelta(days=200))
        self.assertEqual(cf.report(*self.rng)["summary"]["n"], 0)
        self.assertEqual(cf.report(date.today() - timedelta(days=300), date.today() - timedelta(days=100))["summary"]["n"], 1)

    def test_a_first_guess_before_the_period_keeps_the_job_out_even_with_a_later_guess_inside(self):
        job = self.j(self.ann)
        cf.set_guess(job, 50)
        ClosePrediction.objects.update(created_at=timezone.now() - timedelta(days=200))
        cf.set_guess(job, 90)
        self.assertEqual(cf.report(*self.rng)["summary"]["n"], 0)

    def test_pipeline_is_weighed_by_the_latest_guess_and_the_job_value(self):
        a, b, c = self.j(self.ann, "A"), self.j(self.bob, "B"), self.j(self.ann, "C")
        self.est(a, 1000000); self.est(b, 400000)
        c.contract_total_cents = 200000
        c.save()
        cf.set_guess(a, 50); cf.set_guess(b, 25); cf.set_guess(c, 90)
        r = cf.report(*self.rng)
        self.assertEqual(r["pipeline_weighted"], 500000 + 100000 + 180000)
        self.assertEqual(r["pipeline_raw"], 1000000 + 400000 + 200000)
        self.assertEqual(r["pipeline"][0]["customer"], a.primary_contact.name)
        self.sold(a)
        self.assertEqual(len(cf.report(*self.rng)["pipeline"]), 2)             # sold jobs leave the open pipeline

    def test_jobs_with_a_sent_estimate_and_no_guess_are_counted(self):
        a, b = self.j(self.ann, "A"), self.j(self.ann, "B")
        self.est(a); self.est(b)
        cf.set_guess(b, 50)
        self.assertEqual(cf.report(*self.rng)["unguessed"], 1)

    def test_no_estimator_is_shown_plainly(self):
        job = self.j(None)
        cf.set_guess(job, 50)
        self.assertEqual(cf.report(*self.rng)["reps"][0]["name"], cf.NO_REP)


class PageTests(Base):
    def test_report_page_shows_the_numbers(self):
        job = self.j(self.ann)
        cf.set_guess(job, 75)
        self.sold(job)
        r = self.client.get(reverse("close_forecast"))
        self.assertContains(r, "Ann Estimator")
        self.assertContains(r, "cf-buckets")
        self.assertContains(r, "Predicted vs actual")

    def test_picker_saves_and_returns_and_rejects_outside_redirects(self):
        job = self.j(self.ann)
        r = self.client.post(reverse("close_guess", args=[job.pk]), {"percent": "50", "next": reverse("follow_ups")})
        self.assertEqual((r.status_code, r["Location"]), (302, reverse("follow_ups")))
        job.refresh_from_db()
        self.assertEqual(job.close_confidence, 50)
        r = self.client.post(reverse("close_guess", args=[job.pk]), {"percent": "75", "next": "https://evil.example/x"})
        self.assertEqual(r["Location"], reverse("job_overview", args=[job.pk]))
        self.assertEqual(self.client.get(reverse("close_guess", args=[job.pk])).status_code, 405)

    def test_picker_needs_permission(self):
        job = self.j(self.ann)
        self.limited_user("view_job", "view_estimate")
        self.assertEqual(self.client.post(reverse("close_guess", args=[job.pk]), {"percent": "50"}).status_code, 403)
        self.assertIsNone(type(job).objects.get(pk=job.pk).close_confidence)

    def test_follow_ups_and_job_overview_offer_the_picker(self):
        job = self.j(self.ann)
        e = self.est(job)
        Estimate.objects.filter(pk=e.pk).update(sent_at=timezone.now() - timedelta(days=9))
        self.assertContains(self.client.get(reverse("follow_ups")), "Chance this sells")
        page = self.client.get(reverse("job_overview", args=[job.pk]))
        self.assertContains(page, "jo-guess")
        self.assertContains(page, "Chance this sells")

    def test_decided_job_shows_how_the_first_guess_turned_out_and_no_picker(self):
        job = self.j(self.ann)
        cf.set_guess(job, 75)
        self.sold(job)
        page = self.client.get(reverse("job_overview", args=[job.pk]))
        self.assertContains(page, "First guess: <b>75%</b>")
        self.assertNotContains(page, 'name="percent"')
