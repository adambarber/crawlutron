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


def _assert_refused_exact(db_path: Path, ddl: str, expected: str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(ddl)
        conn.commit()
    with pytest.raises(LegacySchemaMismatch) as raised:
        job_store(db_path)
    assert str(raised.value) == expected


@pytest.mark.parametrize(
    ("companion", "ddl", "expected"),
    [
        (
            "crawl_archive_pages",
            'DROP TABLE "crawl_archive_pages"',
            "crawl_archives does not match the declared schema: companion crawl_archive_pages: missing table",
        ),
        (
            "crawl_archive_payloads",
            'DROP TABLE "crawl_archive_payloads"',
            "crawl_archives does not match the declared schema: companion "
            "crawl_archive_payloads: missing table",
        ),
        (
            "crawl_archive_pages",
            'ALTER TABLE "crawl_archive_pages" DROP COLUMN "byte_size"',
            "crawl_archives does not match the declared schema: companion "
            "crawl_archive_pages: missing column: byte_size",
        ),
        (
            "crawl_archive_payloads",
            'ALTER TABLE "crawl_archive_payloads" DROP COLUMN "payload"',
            "crawl_archives does not match the declared schema: companion "
            "crawl_archive_payloads: missing column: payload",
        ),
    ],
    ids=("pages-missing-table", "payloads-missing-table", "pages-dropped-column", "payloads-dropped-column"),
)
def test_archive_companion_drift_is_refused_with_exact_message(tmp_path, companion, ddl, expected):
    db_path = tmp_path / "companion-drift.db"
    job_store(db_path).close()
    _assert_refused_exact(db_path, ddl, expected)


def test_archive_primary_column_drift_is_refused_with_exact_message(tmp_path):
    db_path = tmp_path / "primary-drift.db"
    job_store(db_path).close()
    _assert_refused_exact(
        db_path,
        'ALTER TABLE "crawl_archives" DROP COLUMN "page_count"',
        "crawl_archives does not match the declared schema: missing column: page_count",
    )


def test_every_declared_archive_companion_refuses_when_missing(tmp_path):
    primary = CURRENT_SCHEMAS[StoreSchema.ARCHIVES]
    for companion in COMPANION_SCHEMAS[StoreSchema.ARCHIVES]:
        db_path = tmp_path / f"missing-{companion.name}.db"
        job_store(db_path).close()
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute(f'DROP TABLE "{companion.name}"')
            conn.commit()
        with pytest.raises(LegacySchemaMismatch) as raised:
            job_store(db_path)
        assert str(raised.value) == (
            f"{primary.name} does not match the declared schema: companion {companion.name}: missing table"
        )


# P1: stamp/migrate must refuse to mark 0001_archives_initial when companions are absent/drifted.


def _create_primary_only_archive_db(db_path: Path) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(create_table_sql(CRAWL_ARCHIVES_SCHEMA))
        for index in CRAWL_ARCHIVES_SCHEMA.indexes:
            conn.execute(create_index_sql(CRAWL_ARCHIVES_SCHEMA, index))
        conn.commit()


def _create_drifted_archive_db(db_path: Path, ddl: str) -> None:
    _create_exact_pre_ledger_archive_schema(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(ddl)
        conn.commit()


def _ledger_contains(db_path: Path, migration_id: str) -> bool:
    conn = sqlite3.connect(db_path)
    try:
        present = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='_yoyo_migration'"
            ).fetchone()
            is not None
        )
        if not present:
            return False
        return migration_id in _applied_ids(conn)
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("opener",),
    ((stamp_store,), (migrate_store,)),
    ids=("stamp-store", "migrate-store"),
)
def test_refuses_primary_only_archive_without_polluting_ledger(tmp_path, opener):
    db_path = tmp_path / f"{opener.__name__}-primary-only.db"
    _create_primary_only_archive_db(db_path)
    with pytest.raises(LegacySchemaMismatch) as raised:
        opener(db_path, StoreSchema.ARCHIVES)
    assert str(raised.value) == (
        "crawl_archives does not match the declared schema: companion crawl_archive_pages: missing table; "
        "companion crawl_archive_payloads: missing table"
    )
    assert not _ledger_contains(db_path, MIGRATION_IDS[StoreSchema.ARCHIVES])


@pytest.mark.parametrize(
    ("ddl", "expected"),
    [
        (
            'ALTER TABLE "crawl_archive_pages" DROP COLUMN "byte_size"',
            "crawl_archives does not match the declared schema: companion "
            "crawl_archive_pages: missing column: byte_size",
        ),
        (
            'ALTER TABLE "crawl_archive_payloads" DROP COLUMN "payload"',
            "crawl_archives does not match the declared schema: companion "
            "crawl_archive_payloads: missing column: payload",
        ),
    ],
    ids=("pages-dropped-column", "payloads-dropped-column"),
)
def test_migrate_store_refuses_drifted_pre_ledger_archive_without_polluting_ledger(tmp_path, ddl, expected):
    db_path = tmp_path / "migrate-drifted.db"
    _create_drifted_archive_db(db_path, ddl)
    with pytest.raises(LegacySchemaMismatch) as raised:
        migrate_store(db_path, StoreSchema.ARCHIVES)
    assert str(raised.value) == expected
    assert not _ledger_contains(db_path, MIGRATION_IDS[StoreSchema.ARCHIVES])


def test_job_store_open_refuses_drifted_pre_ledger_archive(tmp_path):
    db_path = tmp_path / "job-open-drifted.db"
    _create_drifted_archive_db(db_path, 'ALTER TABLE "crawl_archive_pages" DROP COLUMN "byte_size"')
    with pytest.raises(LegacySchemaMismatch) as raised:
        job_store(db_path)
    assert str(raised.value) == (
        "crawl_archives does not match the declared schema: companion "
        "crawl_archive_pages: missing column: byte_size"
    )
    assert not _ledger_contains(db_path, MIGRATION_IDS[StoreSchema.ARCHIVES])
