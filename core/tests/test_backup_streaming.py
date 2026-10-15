"""Backups are read a piece at a time so a small server does not run out of memory."""
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase, TransactionTestCase, override_settings

from core import backup as bk
from core.models import Contact


class StreamReaderTests(SimpleTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def write(self, text):
        p = self.tmp / "d.json"
        p.write_text(text, encoding="utf-8")
        return p

    def test_reads_every_record_with_tiny_blocks(self):
        rows = [{"model": "core.contact", "pk": i, "fields": {"name": "Zoë } ] , \"quoted\" " * 3}} for i in range(40)]
        for text in (json.dumps(rows), json.dumps(rows, indent=2), "﻿ \n" + json.dumps(rows) + "\n"):
            p = self.write(text)
            got = list(bk._iter_json(p, block=7))
            self.assertEqual(got, rows)

    def test_counts_by_kind(self):
        p = self.write(json.dumps([{"model": "a.b"}, {"model": "a.b"}, {"model": "c.d"}]))
        self.assertEqual(bk._scan_json(p), ({"a.b": 2, "c.d": 1}, 3))

    def test_unreadable_files_are_refused(self):
        for bad in ("", "{}", "[]", '[{"model": "a.b"}', '[{"nope": 1}]', "[1, 2]", "not json"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                bk._scan_json(self.write(bad))


class SmallPiecesRestoreTests(TransactionTestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.ov = override_settings(BACKUP_DIR=self.base / "b", BACKUP_EXTRA_DIR="", MEDIA_ROOT=self.base / "m")
        self.ov.enable()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.addCleanup(self.ov.disable)

    def test_test_restore_and_real_restore_work_when_loaded_in_tiny_pieces(self):
        for i in range(25):
            Contact.objects.create(name=f"Pat {i}")
        r = bk.make_backup(portable=True)
        with mock.patch.object(bk, "LOAD_CHUNK", 4):
            out = bk.test_restore(r.path)
            self.assertEqual(out["kind"], "portable")
            self.assertEqual(Contact.objects.count(), 25)      # the test changed nothing
            Contact.objects.all().delete()
            bk.restore_backup(r.path)
        self.assertEqual(Contact.objects.count(), 25)
        self.assertEqual(sorted(Contact.objects.values_list("name", flat=True))[0], "Pat 0")

    def test_pieces_are_cleaned_up(self):
        Contact.objects.create(name="Pat")
        r = bk.make_backup(portable=True)
        seen = []
        real = bk._load_json

        def spy(path):
            real(path)
            seen.extend(Path(path).parent.glob("*-part*.json"))
        with mock.patch.object(bk, "_load_json", spy):
            bk.test_restore(r.path)
        self.assertEqual(seen, [])


class TableSizesTests(TransactionTestCase):
    def test_lists_the_biggest_groups_and_a_total(self):
        for i in range(3):
            Contact.objects.create(name=f"Pat {i}")
        total, biggest = bk.table_sizes()
        self.assertGreaterEqual(total, 3)
        self.assertEqual(dict(biggest).get("Contacts"), 3)
        self.assertTrue(all(n > 0 for _, n in biggest))
        self.assertEqual(biggest, sorted(biggest, key=lambda r: -r[1]))


class PageShowsSizesTests(TransactionTestCase):
    def test_backups_page_shows_what_is_in_the_database(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_superuser("boss", "b@example.com", "pw-123456-x")
        self.client.force_login(u)
        for i in range(1200):
            Contact.objects.create(name=f"Pat {i}")
        with override_settings(BACKUP_DIR=Path(tempfile.mkdtemp()), BACKUP_EXTRA_DIR=""):
            html = self.client.get("/app/backups/").content.decode()
        self.assertIn("What is in the database", html)
        self.assertIn("<b>Contacts</b> 1,200", html)
