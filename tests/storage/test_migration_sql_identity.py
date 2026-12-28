"""Every migration's emitted SQL is pinned to its pre-helper spelling (#331).

Add-column migrations are pinned by what they do to a real database:
every step's column spelling, not just the first (#530).
"""

from __future__ import annotations

import importlib.util
import sqlite3
from collections.abc import Callable
from contextlib import closing

import pytest
from yoyo import migrations as _yoyo

from crawlutron.storage.migrations.manifest import (
    CALLER_KEYS_SCHEMA,
    COORDINATION_COOKIES_SCHEMA,
    COORDINATION_COOKIES_SEAL_SCHEMA,
    COORDINATION_COUNTERS_SCHEMA,
    COORDINATION_SYNC_SLOTS_SCHEMA,
    COORDINATION_THROTTLE_BUCKETS_SCHEMA,
    CRAWL_ARCHIVE_PAGES_SCHEMA,
    CRAWL_ARCHIVE_PAYLOADS_SCHEMA,
    CRAWL_ARCHIVES_SCHEMA,
    CRAWL_JOB_FRONTIER_SCHEMA,
    CRAWL_JOBS_SCHEMA,
    CRAWL_SPILL_LEASES_SCHEMA,
    CRAWL_SPILLS_SCHEMA,
    KEY_ADMIN_EVENTS_SCHEMA,
    RESULT_CHUNKS_SCHEMA,
    RESULT_TOTALS_SCHEMA,
    RESULTS_SCHEMA,
    WATCH_DELIVERIES_SCHEMA,
    WATCHES_SCHEMA,
    WATCHES_SEAL_SCHEMA,
    TableSchema,
    create_index_sql,
    create_table_sql,
)
from crawlutron.storage.sqlite_store import table_columns
from tests._job_store_doubles import make_job_store
from tests.chokepoint_paths import REPO_ROOT

MIGRATIONS_ROOT = REPO_ROOT / "packages" / "core" / "src" / "crawlutron" / "storage" / "migrations"

#: A step's apply and rollback: a statement string, or a callable that runs it.
Step = str | Callable[[sqlite3.Connection], None]

# The pre-helper spelling, quoted here so the refactor to shared helpers cannot
# silently move a statement.
_EXPECTED_SQL: dict[str, list[tuple[str, str]]] = {
    "0001_crawl_jobs_initial": [(create_table_sql(CRAWL_JOBS_SCHEMA), 'DROP TABLE "crawl_jobs"')],
    "0001_results_initial": [(create_table_sql(RESULTS_SCHEMA), 'DROP TABLE "results"')],
    "0003_results_add_chunks": [(create_table_sql(RESULT_CHUNKS_SCHEMA), 'DROP TABLE "result_chunks"')],
    "0004_results_retention_totals": [
        (create_table_sql(RESULT_TOTALS_SCHEMA), 'DROP TABLE "result_totals"'),
        (
            'INSERT INTO "result_totals" ("id", "total_bytes", "entry_count") '
            "SELECT 1, COALESCE(SUM(CASE WHEN LENGTH(r.payload) > 0 THEN LENGTH(r.payload) "
            "ELSE COALESCE((SELECT SUM(LENGTH(c.payload)) FROM result_chunks c "
            "WHERE c.request_id = r.request_id), 0) END), 0), COUNT(*) FROM results r",
            'DELETE FROM "result_totals"',
        ),
        (
            create_index_sql(
                RESULTS_SCHEMA,
                next(index for index in RESULTS_SCHEMA.indexes if index.name == "results_stored_at"),
            ),
            'DROP INDEX "results_stored_at"',
        ),
    ],
    "0001_watches_initial": [
        (create_table_sql(WATCHES_SCHEMA), 'DROP TABLE "watches"'),
        *(
            (create_index_sql(WATCHES_SCHEMA, index), f'DROP INDEX "{index.name}"')
            for index in WATCHES_SCHEMA.indexes
        ),
    ],
    "0001_caller_keys_initial": [
        (create_table_sql(CALLER_KEYS_SCHEMA), 'DROP TABLE "caller_keys"'),
        *(
            (create_index_sql(CALLER_KEYS_SCHEMA, index), f'DROP INDEX "{index.name}"')
            for index in CALLER_KEYS_SCHEMA.indexes
        ),
    ],
    "0001_coordination_cookies_initial": [
        (create_table_sql(COORDINATION_COOKIES_SCHEMA), 'DROP TABLE "coordination_cookies"')
    ],
    "0002_coordination_cookies_seal": [
        (create_table_sql(COORDINATION_COOKIES_SEAL_SCHEMA), 'DROP TABLE "cookie_seal"'),
        ('INSERT INTO "cookie_seal" ("sealed_at") VALUES (NULL)', 'DELETE FROM "cookie_seal"'),
    ],
    "0006_watches_seal": [
        (create_table_sql(WATCHES_SEAL_SCHEMA), 'DROP TABLE "watch_seal"'),
        ('INSERT INTO "watch_seal" ("sealed_at") VALUES (NULL)', 'DELETE FROM "watch_seal"'),
    ],
    "0007_watches_add_delivery_outbox": [
        (create_table_sql(WATCH_DELIVERIES_SCHEMA), 'DROP TABLE "watch_deliveries"'),
    ],
    "0001_coordination_throttle_buckets_initial": [
        (
            create_table_sql(COORDINATION_THROTTLE_BUCKETS_SCHEMA),
            'DROP TABLE "coordination_throttle_buckets"',
        ),
        *(
            (
                create_index_sql(COORDINATION_THROTTLE_BUCKETS_SCHEMA, index),
                f'DROP INDEX "{index.name}"',
            )
            for index in COORDINATION_THROTTLE_BUCKETS_SCHEMA.indexes
        ),
    ],
    "0001_coordination_counters_initial": [
        (create_table_sql(COORDINATION_COUNTERS_SCHEMA), 'DROP TABLE "coordination_counters"')
    ],
    "0001_coordination_sync_slots_initial": [
        (create_table_sql(COORDINATION_SYNC_SLOTS_SCHEMA), 'DROP TABLE "coordination_sync_slots"')
    ],
    "0001_crawl_spills_initial": [
        (create_table_sql(CRAWL_SPILLS_SCHEMA), 'DROP TABLE "crawl_spills"'),
        *(
            (create_index_sql(CRAWL_SPILLS_SCHEMA, index), f'DROP INDEX "{index.name}"')
            for index in CRAWL_SPILLS_SCHEMA.indexes
        ),
    ],
    "0002_crawl_spills_shared_fence": [
        (create_table_sql(CRAWL_SPILL_LEASES_SCHEMA), 'DROP TABLE "crawl_spill_leases"'),
    ],
    "0001_key_admin_events_initial": [
        (create_table_sql(KEY_ADMIN_EVENTS_SCHEMA), 'DROP TABLE "key_admin_events"'),
    ],
    "0001_archives_initial": [
        (create_table_sql(CRAWL_ARCHIVES_SCHEMA), 'DROP TABLE "crawl_archives"'),
        *(
            (create_index_sql(CRAWL_ARCHIVES_SCHEMA, index), f'DROP INDEX "{index.name}"')
            for index in CRAWL_ARCHIVES_SCHEMA.indexes
        ),
        (create_table_sql(CRAWL_ARCHIVE_PAGES_SCHEMA), 'DROP TABLE "crawl_archive_pages"'),
        (create_table_sql(CRAWL_ARCHIVE_PAYLOADS_SCHEMA), 'DROP TABLE "crawl_archive_payloads"'),
    ],
    "0009_crawl_jobs_add_indexes": [
        *(
            (create_index_sql(CRAWL_JOBS_SCHEMA, index), f'DROP INDEX "{index.name}"')
            for index in CRAWL_JOBS_SCHEMA.indexes
        ),
    ],
}

# The add-column migrations emit callables; their identity is every column
# they add, spelled as the pre-helper spelling (all steps, in order).
_ADD_COLUMN_SQL: dict[str, list[tuple[str, str, str]]] = {
    "0002_results_add_owner": [("results", "owner", "owner TEXT NOT NULL DEFAULT ''")],
    "0002_watches_add_owner": [("watches", "owner", "owner TEXT NOT NULL DEFAULT ''")],
    "0003_watches_add_claimed_at": [
        ("watches", "claimed_at", "claimed_at REAL"),
        ("watches", "claimed_by", "claimed_by TEXT"),
    ],
    "0005_watches_add_webhook_refusals": [
        ("watches", "webhook_refusals", "webhook_refusals INTEGER NOT NULL DEFAULT 0"),
    ],
    "0004_crawl_jobs_add_owner": [("crawl_jobs", "owner", "owner TEXT NOT NULL DEFAULT ''")],
    "0005_crawl_jobs_add_deleted_at": [("crawl_jobs", "deleted_at", "deleted_at REAL")],
    "0007_crawl_jobs_add_runner_claim": [
        ("crawl_jobs", "claimed_by", "claimed_by TEXT"),
        ("crawl_jobs", "claimed_at", "claimed_at REAL"),
    ],
    "0008_crawl_jobs_add_generation": [
        ("crawl_jobs", "generation", "generation INTEGER NOT NULL DEFAULT 0"),
    ],
    "0010_crawl_jobs_add_frontier_priority": [
        ("crawl_job_frontier", "priority", "priority REAL NOT NULL DEFAULT 0"),
    ],
    "0011_crawl_jobs_add_policy_manifest": [
        ("crawl_jobs", "policy_manifest", "policy_manifest TEXT"),
    ],
    "0002_caller_keys_add_previous": [
        ("caller_keys", "previous_hash", "previous_hash TEXT"),
        ("caller_keys", "previous_rotated_at", "previous_rotated_at REAL"),
    ],
}

#: The schema each add-column migration's target table belongs to.
_TABLE_SCHEMAS: dict[str, TableSchema] = {
    "results": RESULTS_SCHEMA,
    "watches": WATCHES_SCHEMA,
    "crawl_jobs": CRAWL_JOBS_SCHEMA,
    "crawl_job_frontier": CRAWL_JOB_FRONTIER_SCHEMA,
    "caller_keys": CALLER_KEYS_SCHEMA,
}

#: The populated table each add-column migration's target table belongs to.
_BASE_TABLE_SQL: dict[str, str] = {
    table: create_table_sql(schema) for table, schema in _TABLE_SCHEMAS.items()
}

#: Migrations this module does not pin, and why, with the test that executes each:
#: the identity tables above hold spelling, these hold data movement elsewhere.
_UNPINNED: dict[str, str] = {
    "0002_crawl_jobs_drop_canonicalized": "hand-written drop, executed by test_migrations.py",
    "0006_crawl_jobs_split_frontier": "queue carry, executed by test_frontier_table.py",
    "0004_watches_null_ownerless_webhooks": (
        "one-shot data purge, executed by tests/orchestration/test_watch_store.py"
    ),
}

#: A carry migration's pin: (legacy column, companion table, value column, the
#: legacy JSON text, the values that must land in the companion table).
Carry = tuple[str, str, str, str, tuple[str, ...]]

#: Migrations that move rows into companion tables, pinned by what they carry:
#: dropping every row instead of moving it reds here, not in a prose sentence.
_CARRY_SQL: dict[str, tuple[Carry, ...]] = {
    "0003_crawl_jobs_split_accumulators": (
        (
            "results",
            "crawl_job_results",
            "payload",
            '[{"url": "https://legacy.test/r0", "status": "success"},'
            ' {"url": "https://legacy.test/r1", "status": "success"}]',
            (
                '{"url":"https://legacy.test/r0","status":"success"}',
                '{"url":"https://legacy.test/r1","status":"success"}',
            ),
        ),
        (
            "visited",
            "crawl_job_visited",
            "url",
            '["https://legacy.test/v0", "https://legacy.test/v1"]',
            ("https://legacy.test/v0", "https://legacy.test/v1"),
        ),
    ),
}


def _load_steps(migration_id: str) -> list[tuple[Step, Step]]:
    """Each step's (apply, rollback), as yoyo collects it: a statement string
    for the table migrations, a callable for the add-column ones."""
    path = MIGRATIONS_ROOT / f"{migration_id}.py"
    collector = _yoyo.StepCollector(migration=None)
    spec = importlib.util.spec_from_file_location(migration_id, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # yoyo's step() walks the call stack for a frame holding __yoyo_collector__,
    # so setting it on the module's globals is what collects the steps.
    module.__dict__["__yoyo_collector__"] = collector
    spec.loader.exec_module(module)
    pairs: list[tuple[Step, Step]] = []
    for do_add in list(collector.steps):
        wrapper = do_add(True)
        pairs.append((wrapper.step._apply, wrapper.step._rollback))
    return pairs


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}


@pytest.mark.parametrize("migration_id", sorted(_EXPECTED_SQL))
def test_migration_emitted_sql_is_unchanged(migration_id: str) -> None:
    assert _load_steps(migration_id) == _EXPECTED_SQL[migration_id], f"{migration_id} SQL changed"


def _column_info(conn: sqlite3.Connection, table: str, column: str) -> sqlite3.Row:
    row = next((r for r in conn.execute(f'PRAGMA table_info("{table}")') if r[1] == column), None)
    assert row is not None, f"{table}.{column} missing"
    return row


def _assert_column_ddl(conn: sqlite3.Connection, table: str, column: str, column_ddl: str) -> None:
    """Pin the spelling: type, nullability, and default must match the DDL."""
    info = _column_info(conn, table, column)
    tokens = column_ddl.split()
    assert tokens[0] == column, f"{column_ddl} does not name {column}"
    assert tokens[1].upper() == info[2].upper(), f"{column_ddl} declares {info[2]!r} per PRAGMA table_info"
    expect_notnull = "NOT NULL" in column_ddl
    assert (info[3] == 1) == expect_notnull, (
        f"{column_ddl} notnull={info[3]} disagrees with PRAGMA table_info"
    )
    default_at = next((index for index, tok in enumerate(tokens) if tok == "DEFAULT"), None)
    if default_at is None:
        assert info[4] is None, f"{column_ddl} carries {info[4]!r} the spelling does not"
    else:
        spelled = " ".join(tokens[default_at + 1 :])
        assert info[4] == spelled, f"{column_ddl} default {spelled!r} disagrees with {info[4]!r}"


@pytest.mark.parametrize("migration_id", sorted(_ADD_COLUMN_SQL))
def test_add_column_migration_adds_exactly_its_columns(migration_id: str) -> None:
    """Every column every step adds, spelled as the pre-helper spelling was.

    A legacy database that already carries a column no-ops the upgrade, and
    the rollback drops a column only when the migration added it."""
    specs = _ADD_COLUMN_SQL[migration_id]
    pairs = _load_steps(migration_id)
    assert len(pairs) == len(specs), f"{migration_id} has {len(pairs)} steps for {len(specs)} pinned columns"
    for apply_step, rollback_step in pairs:
        assert callable(apply_step) and callable(rollback_step), (
            f"{migration_id} emits a statement, not a callable"
        )

    for (table, column, column_ddl), (apply_step, rollback_step) in zip(specs, pairs, strict=True):
        assert callable(apply_step) and callable(rollback_step), (
            f"{migration_id} emits a statement, not a callable"
        )
        conn = sqlite3.connect(":memory:")
        conn.execute(_BASE_TABLE_SQL[table])
        # The manifest schemas describe the FINAL table, so the column the
        # migration adds is already there: drop it to reach the pre-migration state.
        conn.execute(f'ALTER TABLE "{table}" DROP COLUMN "{column}"')
        assert column not in _columns(conn, table), f"{migration_id} added a column the table already had"

        apply_step(conn)
        assert column in _columns(conn, table), f"{migration_id} did not add {column}"
        _assert_column_ddl(conn, table, column, column_ddl)

        # The legacy path: a database already carrying the column is a no-op.
        apply_step(conn)
        assert column in _columns(conn, table), f"{migration_id} dropped {column} on a second apply"

        rollback_step(conn)
        assert column not in _columns(conn, table), f"{migration_id} left {column} behind"
        rollback_step(conn)
        conn.close()


@pytest.mark.parametrize(
    ("table", "column", "column_ddl"),
    [spec for specs in _ADD_COLUMN_SQL.values() for spec in specs],
)
def test_each_add_column_pin_matches_the_manifest(table: str, column: str, column_ddl: str) -> None:
    """The migration's spelling and the manifest's declaration are two sources and must
    agree: a default either one moves alone reds here.
    """
    declared = next((entry for entry in _TABLE_SCHEMAS[table].columns if entry.name == column), None)
    assert declared is not None, f"{column_ddl} adds {table}.{column}, which the manifest does not declare"

    tokens = column_ddl.split()
    assert declared.sqlite_type == tokens[1].upper(), (
        f"{table}.{column}: migration says {tokens[1]!r}, manifest {declared.sqlite_type!r}"
    )
    assert declared.not_null == ("NOT NULL" in column_ddl), (
        f"{table}.{column}: migration says NOT NULL={'NOT NULL' in column_ddl}, manifest {declared.not_null}"
    )
    default_at = next((index for index, tok in enumerate(tokens) if tok == "DEFAULT"), None)
    spelled = None if default_at is None else " ".join(tokens[default_at + 1 :])
    assert declared.default == spelled, (
        f"{table}.{column}: migration default {spelled!r}, manifest {declared.default!r}"
    )


def test_every_migration_is_pinned() -> None:
    """No migration may arrive unpinned.

    A migration the pin tables do not name is a migration whose shape nothing
    holds, and the next refactor could move it without anything noticing."""
    on_disk = {path.stem for path in MIGRATIONS_ROOT.glob("0*.py")}
    pinned = set(_EXPECTED_SQL) | set(_ADD_COLUMN_SQL) | set(_CARRY_SQL) | set(_UNPINNED)
    assert on_disk == pinned, (
        f"migrations not pinned by this module: {sorted(on_disk - pinned)}; "
        f"pinned but absent: {sorted(pinned - on_disk)}"
    )


@pytest.mark.parametrize("migration_id", sorted(_CARRY_SQL))
def test_carry_migration_moves_rows_into_their_companion_table(migration_id: str, tmp_path) -> None:
    """A carry migration moves rows; deleting them instead reds on the landed values."""
    apply_step, _rollback = _load_steps(migration_id)[0]
    assert callable(apply_step), f"{migration_id} emits a statement, not a callable"
    store = make_job_store(tmp_path)
    try:
        job = store.create("https://example.test/", {"limits": {"max_depth": 1}})
        landed: dict[str, tuple[str, ...]] = {}
        with closing(sqlite3.connect(store.db_path)) as conn:
            for column, table, _value_column, legacy, _expected in _CARRY_SQL[migration_id]:
                conn.execute(f"ALTER TABLE crawl_jobs ADD COLUMN \"{column}\" TEXT NOT NULL DEFAULT '[]'")
                conn.execute(f'UPDATE crawl_jobs SET "{column}" = ? WHERE job_id = ?', (legacy, job.job_id))
                conn.execute(f'DELETE FROM "{table}" WHERE job_id = ?', (job.job_id,))
            apply_step(conn)
            for _column, table, value_column, _legacy, _expected in _CARRY_SQL[migration_id]:
                landed[table] = tuple(
                    str(row[0])
                    for row in conn.execute(
                        f'SELECT "{value_column}" FROM "{table}" WHERE job_id = ? ORDER BY rowid',
                        (job.job_id,),
                    ).fetchall()
                )
            surviving = {column.name for column in table_columns(conn, "crawl_jobs")}
    finally:
        store.close()

    for column, table, _value_column, _legacy, expected in _CARRY_SQL[migration_id]:
        assert landed[table] == expected, f"{migration_id} lost {table} rows: {landed[table]}"
        assert column not in surviving, f"{migration_id} left the {column} column behind"
