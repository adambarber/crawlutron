"""ArchiveSink payload seam: exact bytes, idempotent append, replace, delete and txn fences."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from typing import cast

import pytest

from crawlutron.storage.archive_sink import (
    ArchiveSink,
    ArchiveWriteOutcome,
    SQLiteArchiveSink,
)
from crawlutron.storage.migrations import (
    MIGRATION_IDS,
    MIGRATION_SEQUENCES,
    StoreSchema,
    create_table_sql,
    schema_drift,
)
from crawlutron.storage.migrations.manifest import (
    COMPANION_SCHEMAS,
    CRAWL_ARCHIVE_PAGES_SCHEMA,
    CRAWL_ARCHIVE_PAYLOADS_SCHEMA,
    CRAWL_ARCHIVES_SCHEMA,
    CURRENT_SCHEMAS,
    INT64_EXCLUSIVE_BOUND,
)
from crawlutron.storage.safe_db import ReadRejected, WriteRejected, txn_write
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

_ARCHIVE = "archive-one"
_SIBLING = "archive-sibling"
_HOSTILE_IDS = (
    "",
    "plain",
    "a' OR 1=1 --",
    'a" OR "1"="1',
    "semi;colon",
    "nul\x00byte",
    "unicode-é-日本語-🙂",
    "new\nline\ttab",
    "slash\\backslash",
    "x'); DROP TABLE crawl_archive_payloads; --",
    "a" * 512,
)


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute(create_table_sql(CRAWL_ARCHIVE_PAYLOADS_SCHEMA))
    return conn


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    connection = _connect()
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def sink() -> ArchiveSink:
    return SQLiteArchiveSink()


def _write(
    conn: sqlite3.Connection,
    operation: Callable[[sqlite3.Connection, str, list[tuple[int, bytes]]], ArchiveWriteOutcome],
    archive_id: str,
    pages: list[tuple[int, bytes]],
) -> ArchiveWriteOutcome:
    with txn_write(conn, owner="test.archive_sink"):
        return operation(conn, archive_id, pages)


def _delete(conn: sqlite3.Connection, sink: ArchiveSink, archive_id: str) -> ArchiveWriteOutcome:
    with txn_write(conn, owner="test.archive_sink"):
        return sink.delete_archive(conn, archive_id)


def _row_count(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM crawl_archive_payloads").fetchone()[0])


def test_manifest_schema_declares_the_durable_payload_table_shape():
    """The declared columns, types, nullability and composite key are the contract."""
    assert CRAWL_ARCHIVE_PAYLOADS_SCHEMA.name == "crawl_archive_payloads"
    columns = tuple(
        (column.name, column.sqlite_type, column.not_null, column.default, column.primary_key_position)
        for column in CRAWL_ARCHIVE_PAYLOADS_SCHEMA.columns
    )
    assert columns == (
        ("archive_id", "TEXT", False, None, 1),
        ("seq", "INTEGER", False, None, 2),
        ("payload", "BLOB", True, None, 0),
    )
    assert CRAWL_ARCHIVE_PAYLOADS_SCHEMA.indexes == ()


def test_created_table_matches_the_manifest_with_zero_drift(conn):
    assert schema_drift(conn, CRAWL_ARCHIVE_PAYLOADS_SCHEMA) == ()
    ddl = create_table_sql(CRAWL_ARCHIVE_PAYLOADS_SCHEMA)
    assert '"payload" BLOB NOT NULL' in ddl
    assert 'PRIMARY KEY ("archive_id", "seq")' in ddl


def test_archive_schema_owns_only_its_tables_and_reuses_no_existing_store_tables():
    """Slice two registers ARCHIVES with its two companions and no other schema owns them."""
    assert StoreSchema.ARCHIVES.value == "archives"
    assert CURRENT_SCHEMAS[StoreSchema.ARCHIVES] is CRAWL_ARCHIVES_SCHEMA
    assert COMPANION_SCHEMAS[StoreSchema.ARCHIVES] == (
        CRAWL_ARCHIVE_PAGES_SCHEMA,
        CRAWL_ARCHIVE_PAYLOADS_SCHEMA,
    )
    assert MIGRATION_SEQUENCES[StoreSchema.ARCHIVES] == ("0001_archives_initial",)
    assert MIGRATION_IDS[StoreSchema.ARCHIVES] == "0001_archives_initial"
    archive_tables = {
        CRAWL_ARCHIVES_SCHEMA.name,
        CRAWL_ARCHIVE_PAGES_SCHEMA.name,
        CRAWL_ARCHIVE_PAYLOADS_SCHEMA.name,
    }
    for schema in StoreSchema:
        if schema is StoreSchema.ARCHIVES:
            continue
        assert CURRENT_SCHEMAS[schema].name not in archive_tables
        assert not archive_tables & {table.name for table in COMPANION_SCHEMAS.get(schema, ())}
    assert archive_tables.isdisjoint({"crawl_spills", "results", "crawl_job_results", "result_chunks"})
    other_migrations = {
        name
        for schema, sequence in MIGRATION_SEQUENCES.items()
        if schema is not StoreSchema.ARCHIVES
        for name in sequence
    }
    assert "0001_archives_initial" not in other_migrations
    migrations_root = REPO_ROOT / "packages/core/src/crawlutron/storage/migrations"
    for name in sorted(other_migrations):
        text = read_file_text(migrations_root / f"{name}.py").lower()
        assert all(table not in text for table in archive_tables), name
    assert (migrations_root / "0001_archives_initial.py").is_file()


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"\x00\x01\xff\xfe",
        "héllo 日本語 🙂".encode(),
        bytes(range(256)),
    ],
    ids=["empty", "binary", "unicode", "all-bytes"],
)
def test_append_read_round_trips_exact_payload_bytes(conn, sink, payload):
    outcome = _write(conn, sink.append_pages, _ARCHIVE, [(3, payload)])
    assert outcome == ArchiveWriteOutcome(written=1, skipped=0, deleted=0)
    recovered = sink.read_page(conn, _ARCHIVE, 3)
    assert type(recovered) is bytes
    assert recovered == payload


def test_read_page_answers_none_for_an_absent_sequence(conn, sink):
    assert sink.read_page(conn, _ARCHIVE, 0) is None
    _write(conn, sink.append_pages, _ARCHIVE, [(1, b"one")])
    assert sink.read_page(conn, _ARCHIVE, 0) is None
    assert sink.read_page(conn, _ARCHIVE, 1) == b"one"


def test_append_is_idempotent_first_wins_for_existing_and_same_batch_duplicates(conn, sink):
    first = _write(
        conn, sink.append_pages, _ARCHIVE, [(0, b"first"), (1, b"second"), (0, b"same-batch-loser")]
    )
    assert first == ArchiveWriteOutcome(written=2, skipped=1, deleted=0)
    second = _write(conn, sink.append_pages, _ARCHIVE, [(0, b"changed"), (1, b"changed"), (2, b"third")])
    assert second == ArchiveWriteOutcome(written=1, skipped=2, deleted=0)
    assert sink.read_pages(conn, _ARCHIVE) == [
        (0, b"first"),
        (1, b"second"),
        (2, b"third"),
    ]


def test_append_empty_pages_is_a_noop_outcome(conn, sink):
    assert _write(conn, sink.append_pages, _ARCHIVE, []) == ArchiveWriteOutcome(
        written=0, skipped=0, deleted=0
    )
    assert _row_count(conn) == 0


def test_replace_replaces_deletes_old_sequences_and_shrinks(conn, sink):
    seed = [(index, f"seed-{index}".encode()) for index in range(4)]
    _write(conn, sink.append_pages, _ARCHIVE, seed)
    shrunk = _write(conn, sink.replace_pages, _ARCHIVE, [(0, b"new-zero"), (1, b"new-one")])
    assert shrunk == ArchiveWriteOutcome(written=2, skipped=0, deleted=4)
    assert sink.read_pages(conn, _ARCHIVE) == [(0, b"new-zero"), (1, b"new-one")]
    assert sink.read_page(conn, _ARCHIVE, 2) is None
    assert sink.read_page(conn, _ARCHIVE, 3) is None


def test_replace_with_empty_pages_clears_the_archive(conn, sink):
    _write(conn, sink.append_pages, _ARCHIVE, [(0, b"a"), (1, b"b"), (2, b"c")])
    outcome = _write(conn, sink.replace_pages, _ARCHIVE, [])
    assert outcome == ArchiveWriteOutcome(written=0, skipped=0, deleted=3)
    assert sink.read_pages(conn, _ARCHIVE) == []
    assert _row_count(conn) == 0


def test_replace_refuses_duplicate_sequences_before_deleting_existing_rows(conn, sink):
    _write(conn, sink.append_pages, _ARCHIVE, [(0, b"keep")])
    with txn_write(conn, owner="test"):
        with pytest.raises(WriteRejected, match="duplicate"):
            sink.replace_pages(conn, _ARCHIVE, [(1, b"a"), (1, b"b")])
    assert sink.read_pages(conn, _ARCHIVE) == [(0, b"keep")]


def test_replace_refuses_non_bytes_payload_before_deleting_existing_rows(conn, sink):
    _write(conn, sink.append_pages, _ARCHIVE, [(0, b"keep")])
    bad = cast(list[tuple[int, bytes]], [(1, "not-bytes")])
    with txn_write(conn, owner="test"):
        with pytest.raises(WriteRejected, match="bytes"):
            sink.replace_pages(conn, _ARCHIVE, bad)
    assert sink.read_pages(conn, _ARCHIVE) == [(0, b"keep")]


def test_delete_removes_only_the_named_archive_and_reports_counts(conn, sink):
    _write(conn, sink.append_pages, _ARCHIVE, [(0, b"a"), (1, b"b")])
    _write(conn, sink.append_pages, _SIBLING, [(0, b"sibling")])
    outcome = _delete(conn, sink, _ARCHIVE)
    assert outcome == ArchiveWriteOutcome(written=0, skipped=0, deleted=2)
    assert sink.read_pages(conn, _ARCHIVE) == []
    assert sink.read_pages(conn, _SIBLING) == [(0, b"sibling")]
    assert _delete(conn, sink, _ARCHIVE) == ArchiveWriteOutcome(written=0, skipped=0, deleted=0)
    assert _row_count(conn) == 1


def test_read_pages_preserves_sequence_order_regardless_of_insertion_order(conn, sink):
    pages = [(seq, f"page-{seq}-{seq * 7}".encode()) for seq in (5, 0, 3, 1, 4, 2)]
    for seq, payload in pages:
        _write(conn, sink.append_pages, _ARCHIVE, [(seq, payload)])
    assert sink.read_pages(conn, _ARCHIVE) == [(seq, f"page-{seq}-{seq * 7}".encode()) for seq in range(6)]


@pytest.mark.parametrize(
    "archive_id", _HOSTILE_IDS, ids=[f"id-{index}" for index in range(len(_HOSTILE_IDS))]
)
def test_hostile_archive_ids_round_trip_and_isolate_by_parameter_binding(conn, sink, archive_id):
    _write(conn, sink.append_pages, _SIBLING, [(0, b"sibling")])
    _write(conn, sink.append_pages, archive_id, [(0, b"owned"), (1, b"owned-two")])
    assert sink.read_pages(conn, archive_id) == [(0, b"owned"), (1, b"owned-two")]
    assert sink.read_pages(conn, _SIBLING) == [(0, b"sibling")]
    assert _delete(conn, sink, archive_id) == ArchiveWriteOutcome(written=0, skipped=0, deleted=2)
    assert sink.read_pages(conn, archive_id) == []
    assert sink.read_pages(conn, _SIBLING) == [(0, b"sibling")]


def test_writes_refuse_outside_an_active_write_transaction(conn, sink):
    with pytest.raises(WriteRejected, match="outside"):
        sink.append_pages(conn, _ARCHIVE, [])
    with pytest.raises(WriteRejected, match="outside"):
        sink.append_pages(conn, _ARCHIVE, [(0, b"a")])
    with pytest.raises(WriteRejected, match="outside"):
        sink.replace_pages(conn, _ARCHIVE, [(0, b"a")])
    with pytest.raises(WriteRejected, match="outside"):
        sink.delete_archive(conn, _ARCHIVE)
    assert _row_count(conn) == 0


def test_append_joins_the_callers_transaction_and_rolls_back_atomically(conn, sink):
    with pytest.raises(RuntimeError, match="rollback"):
        with txn_write(conn, owner="test"):
            sink.append_pages(conn, _ARCHIVE, [(0, b"a"), (1, b"b")])
            raise RuntimeError("rollback")
    assert sink.read_pages(conn, _ARCHIVE) == []
    assert _row_count(conn) == 0


def test_replace_and_delete_roll_back_with_the_callers_transaction(conn, sink):
    _write(conn, sink.append_pages, _ARCHIVE, [(0, b"keep")])
    with pytest.raises(RuntimeError, match="rollback"):
        with txn_write(conn, owner="test"):
            sink.replace_pages(conn, _ARCHIVE, [(9, b"new")])
            raise RuntimeError("rollback")
    assert sink.read_pages(conn, _ARCHIVE) == [(0, b"keep")]
    with pytest.raises(RuntimeError, match="rollback"):
        with txn_write(conn, owner="test"):
            sink.delete_archive(conn, _ARCHIVE)
            raise RuntimeError("rollback")
    assert sink.read_pages(conn, _ARCHIVE) == [(0, b"keep")]


def test_non_blob_stored_payload_fails_closed_on_both_read_paths(conn, sink):
    conn.execute(
        "INSERT INTO crawl_archive_payloads (archive_id, seq, payload) VALUES (?, ?, ?)",
        (_ARCHIVE, 0, "not-a-blob"),
    )
    with pytest.raises(ReadRejected, match="not a BLOB"):
        sink.read_page(conn, _ARCHIVE, 0)
    with pytest.raises(ReadRejected, match="not a BLOB"):
        sink.read_pages(conn, _ARCHIVE)


@pytest.mark.parametrize("stored_seq", ["not-an-int", 1.5], ids=["text", "real"])
def test_non_integer_stored_sequences_fail_closed_with_the_exact_message(conn, sink, stored_seq):
    """Non-integer stored seqs fail closed; kills the mutant that drops the int guard."""
    conn.execute(
        "INSERT INTO crawl_archive_payloads (archive_id, seq, payload) VALUES (?, ?, ?)",
        (_ARCHIVE, stored_seq, b"payload"),
    )
    expected = f"archive sequence for archive_id={_ARCHIVE!r} is not an integer: {stored_seq!r}"
    with pytest.raises(ReadRejected) as raised:
        sink.read_pages(conn, _ARCHIVE)
    assert str(raised.value) == expected


@pytest.mark.parametrize(
    "payload",
    ["text-not-bytes", bytearray(b"mutable"), None, 7],
    ids=["text", "bytearray", "none", "integer"],
)
def test_non_bytes_write_payloads_are_refused_before_persisting(conn, sink, payload):
    bad = cast(list[tuple[int, bytes]], [(0, payload)])
    with pytest.raises(WriteRejected, match="bytes"):
        _write(conn, sink.append_pages, _ARCHIVE, bad)
    assert _row_count(conn) == 0
    _write(conn, sink.append_pages, _ARCHIVE, [(0, b"ok")])
    assert sink.read_page(conn, _ARCHIVE, 0) == b"ok"


@pytest.mark.parametrize(
    "seq",
    [True, False, -1, 1.0, "0", INT64_EXCLUSIVE_BOUND],
    ids=["true", "false", "negative", "float", "text", "overflow"],
)
def test_invalid_sequences_are_refused_before_persisting(conn, sink, seq):
    bad = cast(list[tuple[int, bytes]], [(seq, b"payload")])
    with pytest.raises(WriteRejected, match="seq"):
        _write(conn, sink.append_pages, _ARCHIVE, bad)
    assert _row_count(conn) == 0


def test_largest_sqlite_sequence_is_accepted_and_readable(conn, sink):
    largest = INT64_EXCLUSIVE_BOUND - 1
    assert _write(conn, sink.append_pages, _ARCHIVE, [(largest, b"edge")]).written == 1
    assert sink.read_page(conn, _ARCHIVE, largest) == b"edge"
    assert sink.read_pages(conn, _ARCHIVE) == [(largest, b"edge")]


def test_read_pages_query_plan_uses_the_primary_key_without_a_temp_btree(conn, sink):
    """EXPLAINs the captured production SELECT; kills the ORDER BY seq + 0 mutant."""
    _write(conn, sink.append_pages, _ARCHIVE, [(0, b"a")])
    trace: list[str] = []
    conn.set_trace_callback(trace.append)
    try:
        assert sink.read_pages(conn, _ARCHIVE) == [(0, b"a")]
    finally:
        conn.set_trace_callback(None)
    selects = [statement for statement in trace if statement.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1, f"expected one emitted SELECT, got {selects!r}"
    plan = conn.execute(f"EXPLAIN QUERY PLAN {selects[0]}").fetchall()
    detail = " ".join(str(row[3]) for row in plan)
    assert "SEARCH crawl_archive_payloads USING INDEX sqlite_autoindex_crawl_archive_payloads_1" in detail
    assert "TEMP B-TREE" not in detail


def test_append_one_new_page_is_one_insert_and_never_rewrites_existing_rows(conn, sink):
    seed = [(index, f"seed-{index}".encode()) for index in range(40)]
    _write(conn, sink.append_pages, _ARCHIVE, seed)
    before_rows = _row_count(conn)
    before_bytes = int(
        conn.execute("SELECT COALESCE(SUM(LENGTH(payload)), 0) FROM crawl_archive_payloads").fetchone()[0]
    )
    trace: list[str] = []
    conn.set_trace_callback(trace.append)
    try:
        outcome = _write(conn, sink.append_pages, _ARCHIVE, [(40, b"new-page")])
    finally:
        conn.set_trace_callback(None)
    assert outcome == ArchiveWriteOutcome(written=1, skipped=0, deleted=0)
    after_rows = _row_count(conn)
    after_bytes = int(
        conn.execute("SELECT COALESCE(SUM(LENGTH(payload)), 0) FROM crawl_archive_payloads").fetchone()[0]
    )
    assert after_rows == before_rows + 1
    assert after_bytes == before_bytes + len(b"new-page")
    statements = [statement.strip().split()[0].upper() for statement in trace if statement.strip()]
    assert statements.count("INSERT") == 1
    assert "DELETE" not in statements
    assert "UPDATE" not in statements
    assert sink.read_pages(conn, _ARCHIVE)[: len(seed)] == seed


def test_duplicate_append_changes_no_rows(conn, sink):
    _write(conn, sink.append_pages, _ARCHIVE, [(0, b"original")])
    before = conn.total_changes
    outcome = _write(conn, sink.append_pages, _ARCHIVE, [(0, b"replacement")])
    assert outcome == ArchiveWriteOutcome(written=0, skipped=1, deleted=0)
    assert conn.total_changes == before
    assert sink.read_page(conn, _ARCHIVE, 0) == b"original"


def test_archive_sink_declares_its_sorted_public_roster():
    """The public surface is one sorted literal roster."""
    from crawlutron.storage import archive_sink

    assert archive_sink.__all__ == ["ArchiveSink", "ArchiveWriteOutcome", "SQLiteArchiveSink"]
