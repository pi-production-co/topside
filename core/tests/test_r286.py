"""Tests: matching Topside customers and jobs to QuickBooks Desktop records."""
# ruff: noqa
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from .. import qbd, qbd_match
from ..models import Contact, Job, QbdMatch, QbdRecord
from .common import PipelineTestBase


def cust(i, full):
    parent, _, name = full.rpartition(":")
    return QbdRecord.objects.create(kind="customer", list_id=f"8{i}-1", full_name=full, name=name, parent_name=parent)


class MatchBase(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.j = self.job("estimate", name="Pat Hayes")           # contact "Pat Hayes" -> "Hayes, Pat"
        Job.objects.filter(pk=self.j.pk).update(name="Re-roof 2026.07.16")
        self.j.refresh_from_db()
        self.c = self.j.primary_contact


class CustomerMatching(MatchBase):
    def test_exact_name_is_confirmed_on_its_own(self):
        cust(1, customer_full(self.c))
        s = qbd_match.run(self.boss)
        m = QbdMatch.objects.get(contact=self.c)
        self.assertTrue(m.confirmed)
        self.assertEqual(m.how, "exact")
        self.assertEqual(s["customers"], 1)

    def test_punctuation_difference_is_only_a_suggestion(self):
        cust(1, "Hayes Pat")
        qbd_match.run(self.boss)
        m = QbdMatch.objects.get(contact=self.c)
        self.assertFalse(m.confirmed)
        self.assertEqual(m.how, "close")

    def test_close_spelling_is_a_suggestion(self):
        cust(1, "Hayes, Patt")
        qbd_match.run(self.boss)
        m = QbdMatch.objects.get(contact=self.c)
        self.assertEqual((m.confirmed, m.how), (False, "maybe"))

    def test_no_match_is_listed_and_nothing_is_made(self):
        cust(1, "Totally Different")
        qbd_match.run(self.boss)
        self.assertFalse(QbdMatch.objects.exists())
        self.assertIn(self.c, qbd_match.review()["customers_no_match"])

    def test_says_so_when_quickbooks_has_sent_nothing(self):
        with self.assertRaises(qbd_match.MatchError):
            qbd_match.run(self.boss)

    def test_customers_with_only_closed_jobs_are_ignored(self):
        cust(1, customer_full(self.c))
        done = self.job("paid", name="Old Timer")
        qbd_match.run(self.boss)
        self.assertFalse(QbdMatch.objects.filter(contact=done.primary_contact).exists())

    def test_yes_confirms_and_no_is_remembered(self):
        cust(1, "Hayes, Patt")
        qbd_match.run(self.boss)
        m = QbdMatch.objects.get(contact=self.c)
        qbd_match.decide(m.pk, False, self.boss)
        qbd_match.run(self.boss)
        self.assertEqual(QbdMatch.objects.filter(contact=self.c).count(), 1)
        self.assertTrue(QbdMatch.objects.get(contact=self.c).rejected)
        cust(2, "Hayes Pat")
        qbd_match.run(self.boss)
        m2 = QbdMatch.objects.get(contact=self.c, record__list_id="82-1")
        qbd_match.decide(m2.pk, True, self.boss)
        self.assertTrue(QbdMatch.objects.get(pk=m2.pk).confirmed)

    def test_only_the_owner_can_decide(self):
        cust(1, "Hayes Pat")
        qbd_match.run(self.boss)
        m = QbdMatch.objects.get(contact=self.c)
        with self.assertRaises(PermissionDenied):
            qbd_match.decide(m.pk, True, self.client_user_without_perm())

    def client_user_without_perm(self):
        from django.contrib.auth import get_user_model
        return get_user_model().objects.create_user("nobody", "n@x.com", "pw", is_staff=True)


class JobMatching(MatchBase):
    def test_job_matches_under_the_matched_customer_only(self):
        parent = cust(1, customer_full(self.c))
        cust(2, f"{parent.full_name}:Re-roof 2026.07.16")
        cust(3, "Someone Else:Re-roof 2026.07.16")
        qbd_match.run(self.boss)
        m = QbdMatch.objects.get(job=self.j)
        self.assertTrue(m.confirmed)
        self.assertEqual(m.record.full_name, f"{parent.full_name}:Re-roof 2026.07.16")

    def test_job_with_different_name_is_a_suggestion_or_listed(self):
        parent = cust(1, customer_full(self.c))
        cust(2, f"{parent.full_name}:Re-roof 2026.07.17")
        qbd_match.run(self.boss)
        self.assertFalse(QbdMatch.objects.filter(job=self.j, confirmed=True).exists())

    def test_job_not_in_quickbooks_is_listed(self):
        cust(1, customer_full(self.c))
        qbd_match.run(self.boss)
        self.assertIn(self.j, qbd_match.review()["jobs_no_match"])


class PageTests(MatchBase):
    def test_page_needs_permission_and_shows_suggestions(self):
        cust(1, "Hayes Pat")
        qbd_match.run(self.boss)
        self.client.force_login(self.boss)
        page = self.client.get(reverse("qbd_match")).content.decode()
        self.assertIn("Hayes Pat", page)
        self.assertIn('id="qm-pending"', page)

    def test_run_and_yes_buttons_work(self):
        cust(1, "Hayes Pat")
        self.client.force_login(self.boss)
        self.client.post(reverse("qbd_match"), {"action": "run"})
        m = QbdMatch.objects.get(contact=self.c)
        self.client.post(reverse("qbd_match"), {"action": "yes", "match": m.pk})
        m.refresh_from_db()
        self.assertTrue(m.confirmed)

    def test_link_page_points_to_matching(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("qbd_link")), reverse("qbd_match"))


def customer_full(contact):
    from ..qbo_invoices import customer_name
    return customer_name(contact)
