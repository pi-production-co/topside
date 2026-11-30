"""The test runner (settings.TEST_RUNNER): Django's own, plus one fix for `manage.py test --keepdb --parallel`.

--keepdb saves the test database between runs, and --parallel gives each worker process its own copy of it (topside_test_1.sqlite3, _2, ...). Django reuses a saved
copy as it is, so after a new migration the worker copies are out of date and every test touching the new column fails with "no such column". The main saved database
is brought up to date by Django; this runner just deletes the worker copies first so each run makes fresh ones from it (a quick file copy).

r369: the same on PostgreSQL, where the worker copies are databases (test_topside_1, _2, ...). There it matters for another reason too: the tests that commit for
real (backups, core/tests/test_real_locks.py) empty every table when they finish, and a kept worker copy would start the next run without the migrations' starting data.
"""
import glob
import os
import re

from django.db import connections
from django.test.runner import DiscoverRunner


def worker_copies():
    """The paths of the per-worker copies of any file-based test database."""
    found = []
    for alias in connections:
        name = (connections[alias].settings_dict.get("TEST") or {}).get("NAME")
        if not name or ":memory:" in str(name) or "mode=memory" in str(name):
            continue
        root, ext = os.path.splitext(str(name))
        found += [p for p in glob.glob(f"{glob.escape(root)}_*{glob.escape(ext)}") if re.fullmatch(rf"{re.escape(root)}_\d+{re.escape(ext)}", p)]
    return found


def postgres_worker_databases(workers):
    """{alias: [names]} of the per-worker copies Django makes of each PostgreSQL test database (its name, then _1, _2, ...)."""
    found = {}
    for alias in connections:
        conn = connections[alias]
        if conn.vendor == "postgresql":
            base = conn.creation._get_test_db_name()
            found[alias] = [f"{base}_{n}" for n in range(1, workers + 1)]
    return found


def drop_postgres_worker_databases(workers):
    for alias, names in postgres_worker_databases(workers).items():
        conn = connections[alias]
        with conn._nodb_cursor() as cursor:
            for name in names:
                cursor.execute(f"DROP DATABASE IF EXISTS {conn.ops.quote_name(name)}")


class Runner(DiscoverRunner):
    def setup_databases(self, **kwargs):
        if self.keepdb and self.parallel > 1:
            for path in worker_copies():
                try:
                    os.remove(path)
                except OSError:
                    pass
            drop_postgres_worker_databases(self.parallel)
        return super().setup_databases(**kwargs)
