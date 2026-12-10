"""The live-schema drift check names what differs from the declared manifest."""

from __future__ import annotations

import sqlite3

from crawlutron.storage.migrations import StoreSchema, legacy_stamp_drift
from crawlutron.storage.migrations.manifest import CRAWL_JOBS_SCHEMA, create_table_sql


def test_a_legacy_column_of_the_wrong_shape_is_named():
    """A stamped legacy table carrying a column of the wrong type is drift."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(create_table_sql(CRAWL_JOBS_SCHEMA))
        conn.execute("ALTER TABLE crawl_jobs ADD COLUMN canonicalized TEXT")

        drift = legacy_stamp_drift(conn, CRAWL_JOBS_SCHEMA, StoreSchema.CRAWL_JOBS)
    finally:
        conn.close()

    assert any(entry.startswith("legacy column canonicalized:") for entry in drift), drift
