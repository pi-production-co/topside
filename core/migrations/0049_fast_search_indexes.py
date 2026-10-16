"""Speed up the search boxes on a PostgreSQL database (the live site). Does nothing on SQLite.

The job pickers search part of a job number, address or customer name ("contains" matching). Ordinary indexes cannot help with
that, so this adds trigram indexes (the pg_trgm extension) on exactly the upper-cased columns Django searches. If the database
refuses the extension, the migration carries on without it: the searches still work, just not as fast.
"""
from django.db import migrations, transaction

INDEXES = [
    ("core_job", "job_number"),
    ("core_job", "hcp_id"),
    ("core_property", "address"),
    ("core_property", "city"),
    ("core_contact", "name"),
    ("core_contact", "phone"),
]


def add_indexes(apps, schema_editor):
    conn = schema_editor.connection
    if conn.vendor != "postgresql":
        return
    try:
        with transaction.atomic(using=conn.alias), conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
            for table, column in INDEXES:
                cur.execute(f'CREATE INDEX IF NOT EXISTS trgm_{table}_{column} ON {table} USING gin (UPPER("{column}") gin_trgm_ops)')
    except Exception as exc:                                      # no permission for the extension: keep going without it
        print(f"  (search indexes skipped: {exc})")


def drop_indexes(apps, schema_editor):
    conn = schema_editor.connection
    if conn.vendor != "postgresql":
        return
    with conn.cursor() as cur:
        for table, column in INDEXES:
            cur.execute(f"DROP INDEX IF EXISTS trgm_{table}_{column}")


class Migration(migrations.Migration):
    dependencies = [("core", "0048_buildings")]
    operations = [migrations.RunPython(add_indexes, drop_indexes)]
