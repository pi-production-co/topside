"""Tests: lead scoring (core/lead_score.py) and its use in the call queue and Prospects list."""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from .. import call_queue, lead_score
from ..models import Contact, Job, Prospect
from .common import DashboardBase


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        lead_score.reset()
        self.addCleanup(lead_score.reset)

    def p(self, name="P", age_days=10, **kw):
        pr = Prospect.objects.create(name=name, phone=kw.pop("phone", "(501) 555-0101"), **kw)
        Prospect.objects.filter(pk=pr.pk).update(created_at=timezone.now() - timedelta(days=age_days))
        pr.refresh_from_db()
        return pr

    def pts(self, pr):
        return lead_score.score(pr)["points"]


class ScoreTests(Base):
    def test_plain_lead_sits_at_base(self):
        self.assertEqual(self.pts(self.p()), lead_score.BASE)

    def test_known_and_ready_scores_higher(self):
        cold = self.p("Cold", age_days=40, interest="repair")
        hot = self.p("Hot", age_days=0, interest="insurance", email="a@b.co", address="1 Elm", decision_maker=True, contact_verified=True, address_verified=True)
        self.assertGreaterEqual(self.pts(hot), lead_score.HOT_AT)
        self.assertLess(self.pts(cold), lead_score.WARM_AT)
        self.assertEqual((lead_score.score(hot)["grade"], lead_score.score(cold)["grade"]), ("hot", "cold"))

    def test_clamped(self):
        self.assertLessEqual(self.pts(self.p(age_days=0, interest="insurance", email="a@b.co", address="x", decision_maker=True, contact_verified=True, address_verified=True,
                                              notes="visit or estimate set")), 100)

    def test_freshness_bands(self):
        self.assertGreater(self.pts(self.p(age_days=0)), self.pts(self.p(age_days=2)))
        self.assertGreater(self.pts(self.p(age_days=2)), self.pts(self.p(age_days=10)))
        self.assertGreater(self.pts(self.p(age_days=10)), self.pts(self.p(age_days=20)))
        self.assertGreater(self.pts(self.p(age_days=20)), self.pts(self.p(age_days=40)))

    def test_visit_set_and_repeated_misses(self):
        base = self.pts(self.p())
        self.assertEqual(self.pts(self.p(notes="Oct 1: Spoke with them, visit or estimate set.")), base + 12)
        self.assertEqual(self.pts(self.p(notes="a: No answer.\nb: No answer.\nc: No answer.")), base - 8)

    def test_existing_customer(self):
        Contact.objects.create(name="Old", phone="(501) 555-0177")
        self.assertEqual(self.pts(self.p(phone="501-555-0177")), lead_score.BASE + 8)

    def test_reasons_listed(self):
        sc = lead_score.score(self.p(interest="insurance", decision_maker=True))
        texts = [t for t, _ in sc["reasons"]]
        self.assertIn("Storm or insurance work", texts)
        self.assertIn("Is the decision maker", texts)


class SourceHistoryTests(Base):
    def make_jobs(self, source, total, sold):
        for i in range(total):
            j = self.job("estimate", name=f"{source}{i}", address=f"{source}{i} St")
            j.lead_source = source
            if i < sold:
                j.sold_at = timezone.now()
            j.save()

    def test_good_source_adds_and_thin_history_is_ignored(self):
        self.make_jobs("Referral", 6, 5)
        self.make_jobs("Flyer", 6, 0)
        self.make_jobs("Tiny", 2, 2)
        lead_score.reset()
        good = self.pts(self.p(source="Referral"))
        bad = self.pts(self.p(source="Flyer"))
        tiny = self.pts(self.p(source="Tiny"))
        self.assertGreater(good, lead_score.BASE)
        self.assertLess(bad, lead_score.BASE)
        self.assertEqual(tiny, lead_score.BASE)

    def test_no_history_means_no_points(self):
        self.assertEqual(self.pts(self.p(source="Referral")), lead_score.BASE)


class QueueTests(Base):
    def test_best_score_first_within_a_group_and_wait_order_available(self):
        waiting = self.p("Waiting", age_days=9)
        better = self.p("Better", age_days=8, interest="insurance", decision_maker=True)
        self.assertEqual([i["prospect"].name for i in call_queue.build(self.boss, "all")["items"]], ["Better", "Waiting"])
        self.assertEqual([i["prospect"].name for i in call_queue.build(self.boss, "all", order="wait")["items"]], ["Waiting", "Better"])

    def test_groups_still_come_first(self):
        called = self.p("Called", age_days=9, first_contact_at=timezone.now(), follow_up_on=timezone.localdate(), interest="insurance", decision_maker=True)
        never = self.p("Never", age_days=9)
        self.assertEqual([i["prospect"].name for i in call_queue.build(self.boss, "all")["items"]], ["Never", "Called"])

    def test_page_shows_score_and_toggle(self):
        self.p("Shown", interest="insurance")
        r = self.client.get(reverse("call_queue"))
        self.assertContains(r, 'id="cq-score"')
        self.assertContains(r, "Why this score")
        self.assertContains(r, "Storm or insurance work")
        self.assertContains(self.client.get(reverse("call_queue") + "?order=wait"), "Longest waiting first")

    def test_prospect_list_has_score_column(self):
        self.p("Listed", interest="insurance")
        self.assertContains(self.client.get(reverse("admin:core_prospect_changelist")), "Score")
        self.assertContains(self.client.get(reverse("admin:core_prospect_changelist")), "Warm")
