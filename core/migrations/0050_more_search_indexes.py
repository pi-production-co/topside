"""More PostgreSQL search indexes, for the Customers page search (see 0049 for why). Does nothing on SQLite."""
from django.db import migrations, transaction

INDEXES = [
    ("core_contact", "email"),
    ("core_contact", "hcp_id"),
    ("core_property", "zip_code"),
    ("core_insuranceclaim", "claim_number"),
    ("core_insuranceclaim", "carrier"),
    ("core_building", "name"),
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
    except Exception as exc:
        print(f"  (search indexes skipped: {exc})")


def drop_indexes(apps, schema_editor):
    conn = schema_editor.connection
    if conn.vendor != "postgresql":
        return
    with conn.cursor() as cur:
        for table, column in INDEXES:
            cur.execute(f"DROP INDEX IF EXISTS trgm_{table}_{column}")


class Migration(migrations.Migration):
    dependencies = [("core", "0049_fast_search_indexes")]
    operations = [migrations.RunPython(add_indexes, drop_indexes)]
