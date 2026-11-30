"""Tests: which saved test database files the test runner treats as stale per-worker copies (core/testrunner.py)."""
import tempfile
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from .. import testrunner


class Fake:
    def __init__(self, name):
        self.settings_dict = {"TEST": {"NAME": name}}


class WorkerCopies(SimpleTestCase):
    def test_only_the_numbered_copies_of_the_saved_database_are_found(self):
        with tempfile.TemporaryDirectory() as d:
            main = Path(d) / "topside_test.sqlite3"
            for name in ("topside_test.sqlite3", "topside_test_1.sqlite3", "topside_test_12.sqlite3", "topside_test_x.sqlite3", "other_1.sqlite3", "topside_test_1.txt"):
                (Path(d) / name).write_text("x")
            with mock.patch.object(testrunner, "connections", {"default": Fake(str(main))}):
                found = sorted(Path(p).name for p in testrunner.worker_copies())
        self.assertEqual(found, ["topside_test_1.sqlite3", "topside_test_12.sqlite3"])        # never the main database, never look-alikes

    def test_a_memory_database_has_no_copies(self):
        for name in (None, ":memory:", "file:memorydb_default?mode=memory&cache=shared"):
            with mock.patch.object(testrunner, "connections", {"default": Fake(name)}):
                self.assertEqual(testrunner.worker_copies(), [])

    def test_postgres_worker_copies_are_named_after_the_test_database(self):
        """r369: on PostgreSQL the worker copies are databases, re-made each --keepdb --parallel run."""
        pg = mock.Mock(vendor="postgresql")
        pg.creation._get_test_db_name.return_value = "test_topside"
        lite = mock.Mock(vendor="sqlite")
        with mock.patch.object(testrunner, "connections", {"default": pg, "other": lite}):
            self.assertEqual(testrunner.postgres_worker_databases(3), {"default": ["test_topside_1", "test_topside_2", "test_topside_3"]})

    def test_the_project_uses_this_runner(self):
        from django.conf import settings
        self.assertEqual(settings.TEST_RUNNER, "core.testrunner.Runner")
