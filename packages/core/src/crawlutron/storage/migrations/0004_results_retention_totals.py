"""Add the shared retained-totals ledger and stored_at retention index."""

from yoyo import step

from crawlutron.storage.migrations.manifest import (
    RESULT_TOTALS_SCHEMA,
    RESULTS_SCHEMA,
    create_index_sql,
    create_table_sql,
)

__depends__ = {"0003_results_add_chunks"}

_STORED_AT_INDEX = next(index for index in RESULTS_SCHEMA.indexes if index.name == "results_stored_at")

_TOTALS_BACKFILL = (
    'INSERT INTO "result_totals" ("id", "total_bytes", "entry_count") '
    "SELECT 1, COALESCE(SUM(CASE WHEN LENGTH(r.payload) > 0 THEN LENGTH(r.payload) "
    "ELSE COALESCE((SELECT SUM(LENGTH(c.payload)) FROM result_chunks c "
    "WHERE c.request_id = r.request_id), 0) END), 0), COUNT(*) FROM results r"
)

steps = [
    step(create_table_sql(RESULT_TOTALS_SCHEMA), 'DROP TABLE "result_totals"'),
    step(_TOTALS_BACKFILL, 'DELETE FROM "result_totals"'),
    step(create_index_sql(RESULTS_SCHEMA, _STORED_AT_INDEX), 'DROP INDEX "results_stored_at"'),
]
