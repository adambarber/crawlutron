"""Archive manifest/migration schema: exact declaration, fresh/rollback, companions and drift."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.storage.migrations import (
    COMPANION_SCHEMAS,
    CURRENT_SCHEMAS,
    LEGACY_COLUMNS,
    MIGRATION_IDS,
    MIGRATION_SEQUENCES,
    ColumnSchema,
    IndexSchema,
    StoreSchema,
    TableSchema,
    migrate_store,
    rollback_store,
    schema_drift,
    stamp_store,
)
from crawlutron.storage.migrations.manifest import (
    CRAWL_ARCHIVE_PAGES_SCHEMA,
    CRAWL_ARCHIVE_PAYLOADS_SCHEMA,
    CRAWL_ARCHIVES_SCHEMA,
    create_index_sql,
    create_table_sql,
)
from crawlutron.storage.migrations.runner import LegacySchemaMismatch
from crawlutron.storage.result_store import CrawlResultStore, CrawlSpillStore
from tests._policy_factories import job_store

_ARCHIVE_TABLES = {"crawl_archives", "crawl_archive_pages", "crawl_archive_payloads"}


def _column_rows(schema: TableSchema) -> tuple[tuple[str, str, bool, str | None, int], ...]:
    return tuple(
        (column.name, column.sqlite_type, column.not_null, column.default, column.primary_key_position)
        for column in schema.columns
    )


def _archive_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(name) for (name,) in rows if str(name).startswith("crawl_archive")}


def _index_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL")
    return {str(row[0]) for row in rows}


def _applied_ids(conn: sqlite3.Connection) -> set[str]:
    return {str(row[0]) for row in conn.execute("SELECT migration_id FROM _yoyo_migration")}


def _assert_archive_companions_current(db_path: Path) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        assert _archive_tables(conn) == _ARCHIVE_TABLES
        assert "crawl_archives_owner" in _index_names(conn)
        assert schema_drift(conn, CRAWL_ARCHIVES_SCHEMA, StoreSchema.ARCHIVES) == ()
        for table in (CRAWL_ARCHIVE_PAGES_SCHEMA, CRAWL_ARCHIVE_PAYLOADS_SCHEMA):
            assert schema_drift(conn, table) == ()
        assert "0001_archives_initial" in _applied_ids(conn)


def _create_exact_pre_ledger_archive_schema(db_path: Path) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        for table in (CRAWL_ARCHIVES_SCHEMA, CRAWL_ARCHIVE_PAGES_SCHEMA, CRAWL_ARCHIVE_PAYLOADS_SCHEMA):
            ddl = [create_table_sql(table), *(create_index_sql(table, index) for index in table.indexes)]
            conn.executescript(";\n".join(ddl))
        conn.execute(
            "INSERT INTO crawl_archives (archive_id, source, kind, status, save_intent,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("archive-1", "crawl-ref-1", "crawl", "complete", "archive", 1.0, 2.0),
        )
        conn.commit()


def test_manifest_registration_and_migration_identity_are_exact_and_unique():
    assert StoreSchema.ARCHIVES.value == "archives"
    assert StoreSchema.ARCHIVES in CURRENT_SCHEMAS
    assert CURRENT_SCHEMAS[StoreSchema.ARCHIVES] is CRAWL_ARCHIVES_SCHEMA
    assert COMPANION_SCHEMAS[StoreSchema.ARCHIVES] == (
        CRAWL_ARCHIVE_PAGES_SCHEMA,
        CRAWL_ARCHIVE_PAYLOADS_SCHEMA,
    )
    assert LEGACY_COLUMNS[StoreSchema.ARCHIVES] == ()
    assert MIGRATION_SEQUENCES[StoreSchema.ARCHIVES] == ("0001_archives_initial",)
    assert MIGRATION_IDS[StoreSchema.ARCHIVES] == "0001_archives_initial"
    names = [name for sequence in MIGRATION_SEQUENCES.values() for name in sequence]
    assert names.count("0001_archives_initial") == 1
    assert list(MIGRATION_IDS.values()).count("0001_archives_initial") == 1


def test_archive_tables_declare_exact_columns_defaults_keys_and_indexes():
    assert CRAWL_ARCHIVES_SCHEMA.name == "crawl_archives"
    assert _column_rows(CRAWL_ARCHIVES_SCHEMA) == (
        ("archive_id", "TEXT", False, None, 1),
        ("source", "TEXT", True, None, 0),
        ("owner", "TEXT", True, "''", 0),
        ("kind", "TEXT", True, None, 0),
        ("status", "TEXT", True, None, 0),
        ("save_intent", "TEXT", True, None, 0),
        ("sink_id", "TEXT", True, "'sqlite'", 0),
        ("policy_manifest", "TEXT", False, None, 0),
        ("page_count", "INTEGER", True, "0", 0),
        ("byte_count", "INTEGER", True, "0", 0),
        ("created_at", "REAL", True, None, 0),
        ("updated_at", "REAL", True, None, 0),
        ("deleted_at", "REAL", False, None, 0),
    )
    assert CRAWL_ARCHIVES_SCHEMA.indexes == (IndexSchema("crawl_archives_owner", ("owner", "deleted_at")),)
    assert CRAWL_ARCHIVE_PAGES_SCHEMA.name == "crawl_archive_pages"
    assert _column_rows(CRAWL_ARCHIVE_PAGES_SCHEMA) == (
        ("archive_id", "TEXT", False, None, 1),
        ("seq", "INTEGER", False, None, 2),
        ("url", "TEXT", False, None, 0),
        ("status", "TEXT", False, None, 0),
        ("content_hash", "TEXT", False, None, 0),
        ("sink_key", "TEXT", False, None, 0),
        ("byte_size", "INTEGER", False, None, 0),
    )
    assert CRAWL_ARCHIVE_PAGES_SCHEMA.indexes == ()


def test_fresh_archive_migration_creates_tables_index_ledger_and_keeps_payload_shape(tmp_path):
    db_path = tmp_path / "archives.db"
    migrate_store(db_path, StoreSchema.ARCHIVES)
    assert CRAWL_ARCHIVE_PAYLOADS_SCHEMA.indexes == ()
    assert CRAWL_ARCHIVE_PAYLOADS_SCHEMA == TableSchema(
        name="crawl_archive_payloads",
        columns=(
            ColumnSchema("archive_id", "TEXT", False, None, 1),
            ColumnSchema("seq", "INTEGER", False, None, 2),
            ColumnSchema("payload", "BLOB", True, None, 0),
        ),
    )
    with closing(sqlite3.connect(db_path)) as conn:
        assert _archive_tables(conn) == _ARCHIVE_TABLES
        assert "crawl_archives_owner" in _index_names(conn)
        for table in (CRAWL_ARCHIVES_SCHEMA, CRAWL_ARCHIVE_PAGES_SCHEMA, CRAWL_ARCHIVE_PAYLOADS_SCHEMA):
            assert schema_drift(conn, table) == ()
            assert conn.execute(f'SELECT COUNT(*) FROM "{table.name}"').fetchone()[0] == 0
        assert schema_drift(conn, CRAWL_ARCHIVES_SCHEMA, StoreSchema.ARCHIVES) == ()
        assert _applied_ids(conn) == {"0001_archives_initial"}
        conn.execute(
            "INSERT INTO crawl_archive_payloads (archive_id, seq, payload) VALUES (?, ?, ?)",
            ("archive-1", 0, b"\x00\xff"),
        )
        conn.commit()
        stored = conn.execute(
            "SELECT payload FROM crawl_archive_payloads WHERE archive_id = ? AND seq = ?",
            ("archive-1", 0),
        ).fetchone()[0]
        assert type(stored) is bytes
        assert stored == b"\x00\xff"


def test_rollback_removes_archive_objects_and_reopen_recreates_them_keeping_the_job(tmp_path):
    db_path = tmp_path / "jobs.db"
    store = job_store(db_path)
    job = store.create("https://example.test/", CrawlPolicy())
    job_id = job.job_id
    store.close()
    rollback_store(db_path, StoreSchema.ARCHIVES)
    with closing(sqlite3.connect(db_path)) as conn:
        assert _archive_tables(conn) == set()
        assert "crawl_archives_owner" not in _index_names(conn)
        assert "0001_archives_initial" not in _applied_ids(conn)
        assert conn.execute("SELECT count(*) FROM crawl_jobs WHERE job_id=?", (job_id,)).fetchone()[0] == 1
        assert schema_drift(conn, CURRENT_SCHEMAS[StoreSchema.CRAWL_JOBS], StoreSchema.CRAWL_JOBS) == ()
    reopened = job_store(db_path)
    try:
        loaded = reopened.load(job.job_id)
    finally:
        reopened.close()
    assert loaded is not None
    assert loaded.job_id == job.job_id
    _assert_archive_companions_current(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT count(*) FROM crawl_jobs WHERE job_id=?", (job_id,)).fetchone()[0] == 1


def test_legacy_stamp_accepts_exact_pre_ledger_archive_schema_and_empty_db_refuses(tmp_path):
    stamped_db = tmp_path / "stamped.db"
    _create_exact_pre_ledger_archive_schema(stamped_db)
    assert stamp_store(stamped_db, StoreSchema.ARCHIVES) == "0001_archives_initial"
    with closing(sqlite3.connect(stamped_db)) as conn:
        assert _applied_ids(conn) == {"0001_archives_initial"}
        assert schema_drift(conn, CRAWL_ARCHIVES_SCHEMA, StoreSchema.ARCHIVES) == ()
        assert conn.execute("SELECT COUNT(*) FROM crawl_archives").fetchone()[0] == 1
    empty_db = tmp_path / "empty.db"
    with pytest.raises(LegacySchemaMismatch) as raised:
        stamp_store(empty_db, StoreSchema.ARCHIVES)
    assert str(raised.value) == "cannot stamp missing table crawl_archives"


def test_job_and_result_store_opens_migrate_archive_companions_and_spill_stays_empty(tmp_path):
    jobs_db = tmp_path / "jobs.db"
    job_store(jobs_db).close()
    _assert_archive_companions_current(jobs_db)
    results_db = tmp_path / "results.db"
    CrawlResultStore(results_db).close()
    _assert_archive_companions_current(results_db)
    spills_db = tmp_path / "spills.db"
    CrawlSpillStore(spills_db).close()
    with closing(sqlite3.connect(spills_db)) as conn:
        assert _archive_tables(conn) == set()


@pytest.mark.parametrize(
    ("ddl", "expected"),
    [
        (
            'DROP TABLE "crawl_archive_pages"',
            "crawl_archives does not match the declared schema: companion crawl_archive_pages: missing table",
        ),
        (
            'DROP INDEX "crawl_archives_owner"',
            "crawl_archives does not match the declared schema: indexes: expected="
            "(IndexSchema(name='crawl_archives_owner', columns=('owner', 'deleted_at'), "
            "unique=False, partial=None),) actual=()",
        ),
        (
            'ALTER TABLE "crawl_archive_pages" DROP COLUMN "byte_size"',
            "crawl_archives does not match the declared schema: "
            "companion crawl_archive_pages: missing column: byte_size",
        ),
    ],
    ids=("missing-companion", "index-drift", "column-drift"),
)
def test_archive_companion_or_index_or_column_drift_is_refused_with_exact_message(tmp_path, ddl, expected):
    db_path = tmp_path / "drift.db"
    job_store(db_path).close()
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(ddl)
        conn.commit()
    with pytest.raises(LegacySchemaMismatch) as raised:
        job_store(db_path)
    assert str(raised.value) == expected
