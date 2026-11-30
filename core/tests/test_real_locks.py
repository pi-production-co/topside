"""Tests: the r367/r368 "hold the row" fixes, with two real database connections at once (r369).

The other tests for these fixes run on one connection and can only imitate the timing. These start the second person in a real thread with its
own connection while the first still holds the row, check that the second one actually WAITS, then let the first finish and check what the
second one did. Row locks only exist on PostgreSQL (the live database, and the GitHub test run), so on SQLite these are skipped.
"""
import threading
import time
import unittest
from datetime import date
from decimal import Decimal
from unittest import mock

from django.db import connection, transaction
from django.test import TransactionTestCase

from core import estimate_workflow as wf
from core import lead_inbox
from core import pay_apps as pa
from core import pipeline as pl
from core.models import Estimate, EstimateLine, Invoice, Job, JobStageHistory, LeadEmail, Prospect
from core.tests.common import PipelineTestBase

WAIT = 0.7          # seconds the second person is given to (wrongly) get through while the first still holds the row


class SecondPerson(threading.Thread):
    """Runs `work` on its own database connection, keeping its result or the error it raised."""

    def __init__(self, work):
        super().__init__(daemon=True)
        self.work, self.result, self.error = work, None, None

    def run(self):
        try:
            self.result = self.work()
        except Exception as exc:                # noqa: BLE001 - the test looks at what was raised
            self.error = exc
        finally:
            connection.close()


@unittest.skipUnless(connection.vendor == "postgresql", "row locks need PostgreSQL; SQLite has none")
class RealLockTests(TransactionTestCase):
    # These commit for real, so Django empties every table afterwards, like the backup tests. Django runs this kind of test after all the
    # ordinary ones, so nothing that needs the migrations' starting data runs after them; a saved (--keepdb) PostgreSQL copy is re-made each
    # parallel run by core/testrunner.py.

    def setUp(self):
        PipelineTestBase.setUp(self)

    job = PipelineTestBase.job

    def while_holding(self, first, second):
        """Do `first` inside a transaction, start `second` meanwhile, and check it waits until `first` is committed."""
        with transaction.atomic():
            first()
            other = SecondPerson(second)
            other.start()
            time.sleep(WAIT)
            self.assertTrue(other.is_alive(), "the second person was not held back while the first one held the row")
        other.join(timeout=30)
        self.assertFalse(other.is_alive(), "the second person never finished")
        return other

    def test_two_people_moving_the_same_pipeline_card(self):
        j = self.job("lead")
        stale = Job.objects.get(pk=j.pk)                                   # what the second person's board request loaded
        other = self.while_holding(lambda: pl.move_job(Job.objects.get(pk=j.pk), self.s["estimate"].pk, self.boss),
                                   lambda: pl.move_job(stale, self.s["lost"].pk))
        self.assertIsInstance(other.error, pl.PipelineError)
        self.assertIn("by someone else", str(other.error))
        self.assertEqual(Job.objects.get(pk=j.pk).stage, self.s["estimate"])
        self.assertEqual(JobStageHistory.objects.filter(job=j).count(), 1)

    def test_two_people_copying_the_same_estimate(self):
        j = self.job("estimate")
        est = Estimate.objects.create(job=j, version=1)
        EstimateLine.objects.create(estimate=est, description="Shingles", quantity=1, unit_price_cents=100000)
        other = self.while_holding(lambda: wf.copy_version(est), lambda: wf.copy_version(est))
        self.assertIsNone(other.error)
        self.assertEqual(sorted(Estimate.objects.filter(job=j).values_list("version", flat=True)), [1, 2, 3])

    def test_two_people_making_a_pay_application_on_the_same_job(self):
        j = self.job("contracted", contract_total_cents=10_000_000)
        pa.save_setup(j, Decimal("10.0"), [{"description": "Roof", "scheduled_cents": 10_000_000}])
        item = j.sov_lines.get()

        def make():
            return pa.create(Job.objects.get(pk=j.pk), {item.pk: (1_000_000, 0)}, False, date(2026, 10, 31))

        other = self.while_holding(make, make)
        self.assertIsInstance(other.error, pa.PayAppError)
        self.assertEqual(list(Invoice.objects.filter(job=j).values_list("application_no", flat=True)), [1])

    def test_two_mailbox_reads_seeing_the_same_reply(self):
        Prospect.objects.create(name="Ann Lee", phone="501-555-0101", email="ann@x.com")

        def read():
            return lead_inbox.ingest("Ann Lee <ann@x.com>", "Re: your roof", "Thursday works.", "<same@x>")

        with mock.patch.object(lead_inbox, "_tell_team") as told:
            other = self.while_holding(read, read)
        self.assertIsNone(other.error)
        self.assertIsNone(other.result)                                   # the second read stored nothing
        self.assertEqual(LeadEmail.objects.filter(message_id="<same@x>").count(), 1)
        self.assertEqual(told.call_count, 1)
