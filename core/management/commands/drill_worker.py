"""Part of the restore drill (core/backup.py drill_restore). Not for people to run by hand: it is started by the drill in its own process, with TOPSIDE_DRILL_DB pointing at a scratch file.

It builds the tables, loads the backup's records into them and checks the numbers and the links, then prints one line starting "DRILL " with the result as JSON. It refuses to run unless
the database it was given is that scratch file, so it can never touch the live database.
"""
import json
import os
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand

from core import backup


def _say(**kw):
    print("DRILL " + json.dumps(kw), flush=True)


class Command(BaseCommand):
    help = "Internal: load a backup's data.json into the scratch database of a restore drill."

    def add_arguments(self, parser):
        parser.add_argument("data_json")

    def handle(self, *args, **opts):
        from django.apps import apps
        from django.contrib.auth.models import Group
        from django.db import connection
        scratch = os.environ.get(backup.DRILL_ENV, "")
        name = str(settings.DATABASES["default"]["NAME"])
        if not scratch or name != scratch or settings.DATABASES["default"]["ENGINE"] != "django.db.backends.sqlite3" or "topside-drill-" not in name:
            _say(ok=False, error="This command only runs inside a restore drill, on its scratch database.")
            raise SystemExit(2)
        snap = Path(opts["data_json"])
        try:
            expected, total = backup._scan_json(snap)
            call_command("migrate", interactive=False, verbosity=0)
            call_command("flush", interactive=False, verbosity=0)                      # the same clean start a real restore makes
            Group.objects.all().delete()
            with tempfile.TemporaryDirectory(prefix="topside-drill-parts-") as tmp:
                pieces, batch = [], []

                def flush_batch():
                    if batch:
                        piece = Path(tmp) / f"part{len(pieces):05d}.json"
                        piece.write_text(json.dumps(batch), encoding="utf-8")
                        pieces.append(str(piece))
                        batch.clear()

                for obj in backup._iter_json(snap):
                    batch.append(obj)
                    if len(batch) >= backup.LOAD_CHUNK:
                        flush_batch()
                flush_batch()
                call_command("loaddata", *pieces, verbosity=0)
            for label, n in expected.items():
                if not (label.startswith("core.") or label in ("auth.user", "auth.group")):
                    continue
                have = apps.get_model(label).objects.count()
                if have != n:
                    _say(ok=False, error=f"The numbers did not match. {label}: the backup has {n}, the scratch copy has {have}.")
                    raise SystemExit(1)
            connection.check_constraints()
        except SystemExit:
            raise
        except Exception as e:                                       # noqa: BLE001
            _say(ok=False, error=f"{type(e).__name__}: {e}"[:400])
            raise SystemExit(1)
        _say(ok=True, records=total, kinds=len(expected))
