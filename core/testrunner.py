"""The test runner (settings.TEST_RUNNER): Django's own, plus one fix for `manage.py test --keepdb --parallel`.

--keepdb saves the test database between runs, and --parallel gives each worker process its own copy of it (topside_test_1.sqlite3, _2, ...). Django reuses a saved
copy as it is, so after a new migration the worker copies are out of date and every test touching the new column fails with "no such column". The main saved database
is brought up to date by Django; this runner just deletes the worker copies first so each run makes fresh ones from it (a quick file copy).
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


class Runner(DiscoverRunner):
    def setup_databases(self, **kwargs):
        if self.keepdb and self.parallel > 1:
            for path in worker_copies():
                try:
                    os.remove(path)
                except OSError:
                    pass
        return super().setup_databases(**kwargs)
