"""Tests: job notes sent to the job's customer in QuickBooks (core/qbo_notes.py)."""
# ruff: noqa
from unittest import mock

from django.test import override_settings

from .. import qbo_api, qbo_notes
from ..models import Job, Note, QboConnection
from .common import PhotoBase


@override_settings(QBO_NOTES_INLINE=True)
class NotesSync(PhotoBase):
    def setUp(self):
        super().setUp()
        conn = QboConnection.current()
        conn.status, conn.realm_id, conn.push_notes = "connected", "123", True
        conn.save()
        Job.objects.filter(pk=self.job1.pk).update(qbo_id="77")
        self.job1.refresh_from_db()
        self.box = {"Notes": "", "SyncToken": "3"}
        self.posts = []

        def get(path, params=None):
            return {"Customer": {"Id": "77", **self.box}}

        def post(path, payload, params=None, request_id=""):
            self.posts.append(payload)
            self.box["Notes"] = payload["Notes"]
            self.box["SyncToken"] = str(int(self.box["SyncToken"]) + 1)
            return {"Customer": {"Id": "77"}}

        for target, fn in (("get", get), ("post", post)):
            p = mock.patch.object(qbo_api, target, fn)
            p.start()
            self.addCleanup(p.stop)

    def test_note_save_updates_box_and_keeps_other_text(self):
        self.box["Notes"] = "Accountant: bill monthly"
        Note.objects.create(job=self.job1, body="Gate code 1234", author=self.office)
        self.assertEqual(len(self.posts), 1)
        text = self.posts[0]["Notes"]
        self.assertTrue(text.startswith("Accountant: bill monthly"))
        self.assertIn("[Topside notes]", text)
        self.assertIn("Gate code 1234", text)
        self.assertEqual((self.posts[0]["Id"], self.posts[0]["SyncToken"], self.posts[0]["sparse"]), ("77", "3", True))
        Note.objects.create(job=self.job1, body="Second note")
        self.assertEqual(self.box["Notes"].count("[Topside notes]"), 1)       # our block is replaced, not repeated
        self.assertIn("Second note", self.box["Notes"])
        self.assertIn("Accountant: bill monthly", self.box["Notes"])

    def test_delete_removes_block_and_unchanged_sends_nothing(self):
        n = Note.objects.create(job=self.job1, body="Temp")
        before = len(self.posts)
        self.assertEqual(qbo_notes.sync(self.job1.pk)["action"], "unchanged")
        self.assertEqual(len(self.posts), before)
        n.delete()
        self.assertEqual(self.box["Notes"], "")

    def test_skips_when_off_not_in_quickbooks_or_demo(self):
        Job.objects.filter(pk=self.job2.pk).update(qbo_id="")
        Note.objects.create(job=self.job2, body="Lead note")                       # no sub-customer yet: nothing sent
        self.assertEqual(self.posts, [])
        QboConnection.objects.update(push_notes=False)
        Note.objects.create(job=self.job1, body="Off")
        self.assertEqual(self.posts, [])
        QboConnection.objects.update(push_notes=True)
        with override_settings(DEMO_MODE=True):
            Note.objects.create(job=self.job1, body="Demo")
        self.assertEqual(self.posts, [])

    def test_fits_the_limit(self):
        for i in range(30):
            Note.objects.create(job=self.job1, body=f"Note {i} " + "x" * 300)
        self.assertLessEqual(len(self.box["Notes"]), 2000)
        self.assertIn("more in Topside", self.box["Notes"])

    def test_failure_is_kept_and_note_still_saves(self):
        with mock.patch.object(qbo_api, "post", side_effect=qbo_api.QboError("QuickBooks is busy.")):
            n = Note.objects.create(job=self.job1, body="Still saved")
        self.assertTrue(Note.objects.filter(pk=n.pk).exists())
        self.assertIn("busy", Job.objects.get(pk=self.job1.pk).qbo_notes_error)
        qbo_notes.sync(self.job1.pk)
        self.assertEqual(Job.objects.get(pk=self.job1.pk).qbo_notes_error, "")

    def test_send_all(self):
        Note.objects.create(job=self.job1, body="A")
        self.box["Notes"] = ""
        sent, failed = qbo_notes.send_all()
        self.assertEqual((sent, failed), (1, 0))
