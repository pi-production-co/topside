"""Tests: r200 work type, customer type, callbacks, the review screen and the sales report groups."""
from django.contrib.auth import get_user_model
from django.urls import reverse

from .. import job_class as jc
from .. import sales_report
from ..models import Estimate, EstimateLine, Job
from .common import PhotoBase

W, C = Job.WorkType, Job.CustomerType


class R200Base(PhotoBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("r200boss", "b@x.com", "pw")
        self.client.force_login(self.boss)

    def clone(self, job_type, **kw):
        j = Job.objects.get(pk=self.job1.pk)
        j.pk = j.job_number = None
        j.job_type, j.name, j.hcp_id = job_type, "", ""
        j.work_type = j.customer_type = ""
        for k, v in kw.items():
            setattr(j, k, v)
        j.save()
        return j

    def reroof_words(self, job, *texts):
        est = Estimate.objects.create(job=job)
        for t in texts:
            EstimateLine.objects.create(estimate=est, description=t, quantity=1)
        return est


class FieldTests(R200Base):
    def test_new_job_fills_only_what_the_old_type_settles(self):
        self.assertEqual((self.clone(Job.JobType.REPAIR).work_type, self.clone(Job.JobType.REPAIR).customer_type), ("repair", ""))
        pmp = self.clone(Job.JobType.PMP)
        self.assertEqual((pmp.work_type, pmp.customer_type), ("pmp", ""))
        com = self.clone(Job.JobType.COMMERCIAL)
        self.assertEqual((com.work_type, com.customer_type), ("", "commercial"))
        for t in (Job.JobType.RETAIL, Job.JobType.INSURANCE):
            j = self.clone(t)
            self.assertEqual((j.work_type, j.customer_type), ("", ""))

    def test_a_choice_made_on_a_new_job_is_kept(self):
        j = self.clone(Job.JobType.REPAIR, work_type=W.CONSTRUCTION)
        self.assertEqual(j.work_type, "construction")

    def test_old_job_type_is_untouched_by_the_new_fields(self):
        j = self.clone(Job.JobType.INSURANCE)
        jc.apply_rows([(j.pk, "repair", "commercial")])
        j.refresh_from_db()
        self.assertEqual(j.job_type, Job.JobType.INSURANCE)
        self.assertEqual(j.track, "insurance")

    def test_callback_fields_save(self):
        j = self.clone(Job.JobType.RETAIL, is_callback=True, callback_cost_cents=45000)
        j.refresh_from_db()
        self.assertTrue(j.is_callback)
        self.assertEqual(j.callback_cost_cents, 45000)

    def test_job_form_shows_new_fields(self):
        r = self.client.get(reverse("admin:core_job_add"))
        self.assertContains(r, 'name="work_type"')
        self.assertContains(r, 'name="customer_type"')
        r = self.client.get(reverse("admin:core_job_change", args=[self.job1.pk]) + "?edit=1")      # r396: money and callbacks once the job exists
        self.assertContains(r, 'name="is_callback"')
        self.assertContains(r, 'name="callback_cost_cents"')


class SuggestTests(R200Base):
    def test_suggestions(self):
        self.assertEqual(jc.suggest("retail")[:2], ("reroof", "residential"))
        self.assertEqual(jc.suggest("repair")[:2], ("repair", "residential"))
        self.assertEqual(jc.suggest("commercial")[:2], ("reroof", "commercial"))
        self.assertEqual(jc.suggest("pmp")[:2], ("pmp", ""))

    def test_estimate_wording_beats_a_guess(self):
        w, c, why = jc.suggest("retail", ["Tear-off and disposal, 30 squares"])
        self.assertEqual(w, "reroof")
        w, c, why = jc.suggest("retail", ["Repair leak at chimney flashing"])
        self.assertEqual(w, "repair")
        self.assertIn("estimate", why)

    def test_mixed_wording_changes_nothing(self):
        w, _, _ = jc.suggest("retail", ["Tear-off", "Repair leak"])
        self.assertEqual(w, "reroof")                               # falls back to the guess from the old type


class FilterTests(R200Base):
    def ids(self, **params):
        return {j.pk for j in jc.matching(jc.filters_from(params))}

    def test_default_shows_only_jobs_still_to_do(self):
        done = self.clone(Job.JobType.RETAIL, work_type=W.REROOF, customer_type=C.RESIDENTIAL)
        todo = self.clone(Job.JobType.RETAIL)
        got = self.ids()
        self.assertIn(todo.pk, got)
        self.assertNotIn(done.pk, got)
        self.assertIn(done.pk, self.ids(show="all"))

    def test_old_type_and_contract_range(self):
        a = self.clone(Job.JobType.RETAIL, contract_total_cents=100_000)
        b = self.clone(Job.JobType.RETAIL, contract_total_cents=5_000_000)
        c = self.clone(Job.JobType.INSURANCE, contract_total_cents=1_000_000)
        self.assertEqual(self.ids(jtype="retail", min="$5,000", max="60000") & {a.pk, b.pk, c.pk}, {b.pk})
        self.assertEqual(self.ids(jtype="insurance") & {a.pk, b.pk, c.pk}, {c.pk})

    def test_estimate_text_all_phrases_must_match(self):
        a = self.clone(Job.JobType.RETAIL)
        b = self.clone(Job.JobType.RETAIL)
        self.reroof_words(a, "Tear-off old shingles", "32 squares")
        self.reroof_words(b, "Tear-off old shingles")
        self.assertEqual(self.ids(words="tear-off, squares") & {a.pk, b.pk}, {a.pk})
        self.assertEqual(self.ids(words="tear-off") & {a.pk, b.pk}, {a.pk, b.pk})

    def test_year_and_search(self):
        j = self.clone(Job.JobType.RETAIL)
        year = str(j.created_at.year)
        self.assertIn(j.pk, self.ids(year=year))
        self.assertNotIn(j.pk, self.ids(year="1999"))
        self.assertIn(j.pk, self.ids(q=j.job_number))

    def test_bad_values_are_explained(self):
        for bad in ({"min": "abc"}, {"year": "20x5"}, {"jtype": "nope"}, {"work": "nope"}, {"min": "500", "max": "100"}):
            with self.assertRaises(jc.ReviewError):
                jc.filters_from(bad)


class ApplyTests(R200Base):
    def test_bulk_sets_only_the_chosen_field(self):
        a = self.clone(Job.JobType.RETAIL, customer_type=C.COMMERCIAL)
        b = self.clone(Job.JobType.RETAIL)
        n = jc.apply_bulk([a.pk, b.pk], "reroof", "")
        self.assertEqual(n, 2)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.work_type, a.customer_type), ("reroof", "commercial"))
        self.assertEqual((b.work_type, b.customer_type), ("reroof", ""))

    def test_bulk_needs_a_value_and_a_valid_one(self):
        with self.assertRaises(jc.ReviewError):
            jc.apply_bulk([self.job1.pk], "", "")
        with self.assertRaises(jc.ReviewError):
            jc.apply_bulk([self.job1.pk], "bogus", "")

    def test_apply_sure_has_no_job_limit(self):
        from unittest import mock
        with mock.patch.object(jc, "MAX_BULK", 2):
            for _ in range(4):
                Job.objects.filter(pk=self.clone(Job.JobType.REPAIR).pk).update(work_type="")
            n = jc.apply_sure(jc.filters_from({"show": "all"}))
        self.assertGreaterEqual(n, 4)
        self.assertFalse(Job.objects.filter(job_type="repair", work_type="").exists())

    def test_apply_bulk_all_keeps_set_values_unless_told_to_overwrite(self):
        a = self.clone(Job.JobType.RETAIL)
        b = self.clone(Job.JobType.RETAIL)
        Job.objects.filter(pk=a.pk).update(work_type="")
        Job.objects.filter(pk=b.pk).update(work_type="repair")
        f = jc.filters_from({"show": "all", "jtype": "retail"})
        jc.apply_bulk_all(f, "reroof", "")
        self.assertEqual(Job.objects.get(pk=a.pk).work_type, "reroof")
        self.assertEqual(Job.objects.get(pk=b.pk).work_type, "repair")
        jc.apply_bulk_all(f, "reroof", "", only_blank=False)
        self.assertEqual(Job.objects.get(pk=b.pk).work_type, "reroof")
        with self.assertRaises(jc.ReviewError):
            jc.apply_bulk_all(f, "", "")

    def test_post_bulk_all_from_the_page(self):
        a = self.clone(Job.JobType.RETAIL)
        Job.objects.filter(pk=a.pk).update(work_type="")
        self.client.post(reverse("review_job_types"), {"do": "bulk_all", "show": "all", "jtype": "retail", "bulk_work": "reroof"}, follow=True)
        self.assertEqual(Job.objects.get(pk=a.pk).work_type, "reroof")

    def test_apply_sure_fills_blanks_only(self):
        rep = self.clone(Job.JobType.REPAIR)
        Job.objects.filter(pk=rep.pk).update(work_type="")
        keep = self.clone(Job.JobType.COMMERCIAL, customer_type=C.RESIDENTIAL)
        retail = self.clone(Job.JobType.RETAIL)
        n = jc.apply_sure(jc.filters_from({"show": "all"}))
        rep.refresh_from_db(); keep.refresh_from_db(); retail.refresh_from_db()
        self.assertGreaterEqual(n, 1)
        self.assertEqual(rep.work_type, "repair")
        self.assertEqual(keep.customer_type, "residential")         # a choice already made is never overwritten
        self.assertEqual((retail.work_type, retail.customer_type), ("", ""))


class ReviewPageTests(R200Base):
    def test_page_lists_jobs_with_suggestions(self):
        j = self.clone(Job.JobType.RETAIL)
        r = self.client.get(reverse("review_job_types"))
        self.assertContains(r, j.job_number)
        self.assertContains(r, "Suggested")
        self.assertContains(r, "Review job types")

    def test_bad_filter_shows_message_not_crash(self):
        r = self.client.get(reverse("review_job_types"), {"min": "abc"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "not a dollar amount")

    def test_post_bulk_and_rows_and_sure(self):
        j = self.clone(Job.JobType.RETAIL)
        url = reverse("review_job_types")
        r = self.client.post(url, {"do": "bulk", "pick": [j.pk], "bulk_work": "repair", "bulk_cust": "commercial"}, follow=True)
        self.assertContains(r, "1 job updated")
        j.refresh_from_db()
        self.assertEqual((j.work_type, j.customer_type), ("repair", "commercial"))
        r = self.client.post(url, {"do": "rows", "pick": [j.pk], f"work_{j.pk}": "reroof", f"cust_{j.pk}": "residential"}, follow=True)
        j.refresh_from_db()
        self.assertEqual((j.work_type, j.customer_type), ("reroof", "residential"))
        r = self.client.post(url, {"do": "sure", "show": "all"}, follow=True)
        self.assertEqual(r.status_code, 200)

    def test_bulk_with_nothing_ticked_is_explained(self):
        r = self.client.post(reverse("review_job_types"), {"do": "bulk", "bulk_work": "repair"}, follow=True)
        self.assertContains(r, "Tick the jobs")

    def test_people_who_cannot_change_jobs_are_refused(self):
        u = get_user_model().objects.create_user("nojobs", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("review_job_types")).status_code, 403)
        self.assertEqual(self.client.post(reverse("review_job_types"), {"do": "sure"}).status_code, 403)

    def test_paging_keeps_filters(self):
        for _ in range(jc.PAGE + 2):
            self.clone(Job.JobType.RETAIL)
        r = self.client.get(reverse("review_job_types"), {"jtype": "retail"})
        self.assertContains(r, "jtype=retail&page=2")


class SalesReportGroupTests(R200Base):
    def test_group_by_work_and_customer_and_filter(self):
        today = sales_report.timezone.localdate()
        self.clone(Job.JobType.RETAIL, work_type=W.REROOF, customer_type=C.RESIDENTIAL, sold_at=today, contract_total_cents=100_000)
        self.clone(Job.JobType.RETAIL, sold_at=today, contract_total_cents=50_000)
        rep = sales_report.build(group="work", years=[today.year], today=today)
        labels = {r["label"] for r in rep["rows"]}
        self.assertIn("Re-roof", labels)
        self.assertIn(sales_report.NO_CLASS, labels)
        rep = sales_report.build(group="customer", years=[today.year], today=today, work_type="reroof")
        self.assertEqual({r["label"] for r in rep["rows"]}, {"Residential"})
        for g in ("work", "customer"):
            r = self.client.get(reverse("sales_report"), {"group": g})
            self.assertEqual(r.status_code, 200)
            r = self.client.get(reverse("sales_report_csv"), {"group": g, "work": "reroof"})
            self.assertEqual(r.status_code, 200)


class PasswordFrameTests(R200Base):
    def test_reset_password_page_may_be_framed_by_our_own_site(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_user("framed", password="pw12345!x")
        r = self.client.get(reverse("admin:auth_user_password_change", args=[u.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("X-Frame-Options"), "SAMEORIGIN")
