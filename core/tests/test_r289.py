"""Tests: the QuickBooks write guard, the automatic refresh, and matching Topside's suppliers and subcontractors to QuickBooks vendors."""
# ruff: noqa
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from .. import qbd, qbd_match
from ..models import ChangeLog, QbdJob, QbdMatch, QbdRecord, Subcontractor, Supplier
from .test_qbd import QbdBase


def vendor(i, name):
    return QbdRecord.objects.create(kind="vendor", list_id=f"9{i}-1", full_name=name, name=name)


class WriteGuard(QbdBase):
    def allow(self):
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=False, company_file="", writes_allowed=True)

    def test_writes_are_off_by_default(self):
        with self.assertRaises(ValidationError):
            qbd.enqueue_write("invoice_add", lambda pk: f"<InvoiceAddRq requestID=\"{pk}\"/>", self.owner)
        self.assertFalse(QbdJob.objects.filter(kind="invoice_add").exists())

    def test_allowing_writes_needs_read_only_off(self):
        with self.assertRaises(ValidationError):
            qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, company_file="", writes_allowed=True)
        self.assertFalse(qbd.link().writes_allowed)

    def test_writes_queue_only_when_deliberately_allowed(self):
        self.allow()
        self.assertTrue(qbd.writes_open())
        j = qbd.enqueue_write("invoice_add", lambda pk: f'<InvoiceAddRq requestID="{pk}"/>', self.owner)
        self.assertIn(f'requestID="{j.pk}"', j.body)

    def test_a_read_cannot_go_through_the_write_door(self):
        self.allow()
        with self.assertRaises(ValidationError):
            qbd.enqueue_write("accounts", lambda pk: "", self.owner)

    def test_turning_it_off_again_blocks_it(self):
        self.allow()
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=False, company_file="", writes_allowed=False)
        with self.assertRaises(ValidationError):
            qbd.enqueue_write("invoice_add", lambda pk: "", self.owner)

    def test_a_queued_change_is_never_sent_while_writes_are_off(self):
        j = QbdJob.objects.create(kind="invoice_add", body="<InvoiceAddRq/>")           # somehow in the queue, writes off
        t, flag = self.login()
        self.assertEqual(self.send(t), "")
        j.refresh_from_db()
        self.assertEqual(j.status, QbdJob.Status.FAILED)
        self.assertIn("switched off", j.error)

    def test_reads_still_go_out_when_a_blocked_change_is_ahead_of_them(self):
        QbdJob.objects.create(kind="invoice_add", body="<InvoiceAddRq/>")
        QbdJob.objects.create(kind="company", body='<CompanyQueryRq requestID="9"/>')
        t, flag = self.login()
        self.assertIn("CompanyQueryRq", self.send(t))

    def test_switching_writes_off_drops_changes_already_waiting(self):
        self.allow()
        j = qbd.enqueue_write("invoice_add", lambda pk: "<InvoiceAddRq/>", self.owner)
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=False, company_file="", writes_allowed=False)
        j.refresh_from_db()
        self.assertEqual(j.status, QbdJob.Status.FAILED)
        qbd.enqueue_reads(self.owner)                                    # and the read check is free to run again

    def test_a_change_is_sent_when_writes_are_open(self):
        self.allow()
        j = qbd.enqueue_write("invoice_add", lambda pk: f'<InvoiceAddRq requestID="{pk}"/>', self.owner)
        t, flag = self.login()
        self.assertIn("InvoiceAddRq", self.send(t))
        j.refresh_from_db()
        self.assertEqual(j.status, QbdJob.Status.SENT)

    def test_setup_page_saves_and_logs_the_switches(self):
        self.client.force_login(self.owner)
        r = self.client.post(reverse("qbd_link"), {"action": "settings", "username": "topside", "enabled": "1", "read_only": "1", "writes_allowed": "1", "refresh_hours": "3"}, follow=True)
        self.assertContains(r, "Untick Read-only")
        lk = qbd.link()
        self.assertEqual((lk.writes_allowed, lk.refresh_hours), (False, 0))
        r = self.client.post(reverse("qbd_link"), {"action": "settings", "username": "topside", "enabled": "1", "writes_allowed": "1", "refresh_hours": "3"}, follow=True)
        lk = qbd.link()
        self.assertEqual((lk.writes_allowed, lk.refresh_hours, lk.read_only), (True, 3, False))
        self.assertContains(r, "changes to QuickBooks <b>allowed</b>")
        self.assertTrue(ChangeLog.objects.filter(model="qbdlink").exists())

    def test_bad_refresh_choice_is_refused(self):
        with self.assertRaises(ValidationError):
            qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, company_file="", refresh_hours=7)

    def test_only_owner_changes_the_switches(self):
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("qbd_link"), {"action": "settings", "username": "topside", "writes_allowed": "1"})
        self.assertEqual(r.status_code, 403)


class AutoRefresh(QbdBase):
    def setUp(self):
        super().setUp()
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, company_file="", refresh_hours=6)

    def test_first_sign_in_queues_a_pull_when_there_has_never_been_one(self):
        t, flag = self.login()
        self.assertNotEqual(flag, "none")
        self.assertEqual(list(QbdJob.objects.values_list("kind", flat=True)), qbd.READ_ORDER)

    def test_no_new_pull_inside_the_refresh_window(self):
        qbd.enqueue_reads(self.owner)
        QbdJob.objects.update(status=QbdJob.Status.DONE)
        t, flag = self.login()
        self.assertEqual(flag, "none")
        self.assertEqual(QbdJob.objects.count(), len(qbd.READ_ORDER))

    def test_a_new_pull_is_queued_once_it_is_due(self):
        qbd.enqueue_reads(self.owner)
        QbdJob.objects.update(status=QbdJob.Status.DONE, created_at=timezone.now() - timedelta(hours=7))
        t, flag = self.login()
        self.assertNotEqual(flag, "none")
        self.assertEqual(QbdJob.objects.filter(status=QbdJob.Status.QUEUED).count(), len(qbd.READ_ORDER))

    def test_waiting_work_is_not_stacked_on(self):
        qbd.enqueue_reads(self.owner)
        QbdJob.objects.update(created_at=timezone.now() - timedelta(hours=9))
        self.login()
        self.assertEqual(QbdJob.objects.count(), len(qbd.READ_ORDER))

    def test_off_means_only_when_asked(self):
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, company_file="", refresh_hours=0)
        t, flag = self.login()
        self.assertEqual(flag, "none")
        self.assertEqual(QbdJob.objects.count(), 0)

    def test_a_failing_pull_is_not_retried_every_visit(self):
        qbd.enqueue_reads(self.owner)
        QbdJob.objects.update(status=QbdJob.Status.FAILED)
        self.login()
        self.assertEqual(QbdJob.objects.count(), len(qbd.READ_ORDER))

    def test_the_pull_is_read_only(self):
        self.login()
        self.assertFalse(QbdJob.objects.exclude(kind__in=list(qbd.READS)).exists())


class VendorMatching(QbdBase):
    def setUp(self):
        super().setUp()
        QbdRecord.objects.create(kind="customer", list_id="1-1", full_name="Someone", name="Someone")       # run() needs a customer list
        Supplier.objects.all().delete()
        Subcontractor.objects.update(active=False)
        self.sup = Supplier.objects.create(name="ABC Supply")
        self.sub = Subcontractor.objects.create(company="Delta Roofing LLC")

    def test_exact_name_is_confirmed_for_suppliers_and_subs(self):
        vendor(1, "ABC Supply")
        vendor(2, "Delta Roofing LLC")
        s = qbd_match.run(self.owner)
        self.assertEqual(s["vendors"], 2)
        self.assertTrue(QbdMatch.objects.get(supplier=self.sup).confirmed)
        self.assertTrue(QbdMatch.objects.get(subcontractor=self.sub).confirmed)

    def test_near_name_is_a_suggestion_and_a_no_is_remembered(self):
        vendor(1, "A B C Supply")
        s = qbd_match.run(self.owner)
        self.assertEqual(s["vendors_suggested"], 1)
        m = QbdMatch.objects.get(supplier=self.sup)
        self.assertFalse(m.confirmed)
        qbd_match.decide(m.pk, False, self.owner)
        qbd_match.run(self.owner)
        self.assertEqual(QbdMatch.objects.filter(supplier=self.sup).count(), 1)
        self.assertTrue(QbdMatch.objects.get(supplier=self.sup).rejected)

    def test_yes_confirms_the_vendor(self):
        vendor(1, "A B C Supply")
        qbd_match.run(self.owner)
        m = QbdMatch.objects.get(supplier=self.sup)
        qbd_match.decide(m.pk, True, self.owner)
        m.refresh_from_db()
        self.assertTrue(m.confirmed)

    def test_inactive_subs_are_skipped_and_no_vendor_list_means_no_vendor_matching(self):
        self.sub.active = False
        self.sub.save()
        s = qbd_match.run(self.owner)
        self.assertEqual((s["vendors"], s["vendors_suggested"]), (0, 0))
        self.assertEqual(QbdMatch.objects.count(), 0)

    def test_run_twice_does_not_duplicate(self):
        vendor(1, "ABC Supply")
        qbd_match.run(self.owner)
        qbd_match.run(self.owner)
        self.assertEqual(QbdMatch.objects.filter(supplier=self.sup).count(), 1)

    def test_review_lists_vendors_with_no_match(self):
        vendor(1, "ABC Supply")
        qbd_match.run(self.owner)
        rv = qbd_match.review()
        self.assertEqual([(k, n) for k, _, n in rv["vendors_no_match"]], [("subcontractor", "Delta Roofing LLC")])
        self.assertEqual(rv["vendors_done"], 1)

    def test_the_match_page_shows_vendors(self):
        vendor(1, "ABC Supply")
        vendor(2, "D e l t a Roofing LLC")
        qbd_match.run(self.owner)
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_match"))
        self.assertContains(r, "(subcontractor)")
        self.assertContains(r, "vendors matched")
        r = self.client.post(reverse("qbd_match"), {"action": "run"}, follow=True)
        self.assertContains(r, "vendors by exact name")

    def test_a_match_must_have_exactly_one_target(self):
        from django.db import IntegrityError, transaction
        rec = vendor(1, "ABC Supply")
        with self.assertRaises(IntegrityError), transaction.atomic():
            QbdMatch.objects.create(record=rec, supplier=self.sup, subcontractor=self.sub)
        with self.assertRaises(IntegrityError), transaction.atomic():
            QbdMatch.objects.create(record=rec)
