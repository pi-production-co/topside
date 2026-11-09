"""Tests: calmer change colours on the dashboard, and imported notes kept out of Recent activity."""
# ruff: noqa
from .. import dashboard as dash
from ..models import Note
from .common import PipelineTestBase


class ToneTests(PipelineTestBase):
    def tone(self, v, p, money=False):
        return dash.Stat("x", "X", v, p, money=money).tone

    def test_small_moves_are_grey(self):
        self.assertEqual(self.tone(102, 100), "same")
        self.assertEqual(self.tone(95, 100), "same")

    def test_growth_is_green(self):
        self.assertEqual(self.tone(130, 100), "up")

    def test_mild_drop_is_amber_and_big_drop_is_red(self):
        self.assertEqual(self.tone(80, 100), "dip")
        self.assertEqual(self.tone(60, 100), "down")

    def test_tiny_counts_stay_grey_but_money_does_not(self):
        self.assertEqual(self.tone(1, 3), "same")
        self.assertEqual(self.tone(100000, 300000, money=True), "down")

    def test_nothing_to_compare_with(self):
        self.assertEqual(self.tone(5, 0), "same")


class ActivityTests(PipelineTestBase):
    def test_imported_notes_are_left_out_but_staff_notes_stay(self):
        imported = self.job("lead", name="Old Imported", hcp_id="hcp_9")
        fresh = self.job("lead", name="Fresh Customer")
        Note.objects.create(job=imported, body="Imported chatter about shingles")
        Note.objects.create(job=imported, body="Staff wrote this today", author=self.boss)
        Note.objects.create(job=fresh, body="System note on a new job")
        texts = " | ".join(i["text"] for i in dash._activity())
        self.assertNotIn("Imported chatter", texts)
        self.assertIn("Staff wrote this today", texts)
        self.assertIn("System note on a new job", texts)
