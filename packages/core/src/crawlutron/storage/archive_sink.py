"""Internal payload-bytes archive seam over the durable SQLite payload table."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from crawlutron.storage.migrations.manifest import INT64_EXCLUSIVE_BOUND
from crawlutron.storage.safe_db import ReadRejected, WriteRejected, in_txn, txn_read

__all__ = ["ArchiveSink", "ArchiveWriteOutcome", "SQLiteArchiveSink"]

_PageBatch = Sequence[tuple[int, bytes]]

_APPEND_SQL = "INSERT OR IGNORE INTO crawl_archive_payloads (archive_id, seq, payload) VALUES (?, ?, ?)"
_REPLACE_SQL = "INSERT INTO crawl_archive_payloads (archive_id, seq, payload) VALUES (?, ?, ?)"
_DELETE_SQL = "DELETE FROM crawl_archive_payloads WHERE archive_id = ?"
_READ_PAGE_SQL = "SELECT payload FROM crawl_archive_payloads WHERE archive_id = ? AND seq = ?"
_READ_PAGES_SQL = "SELECT seq, payload FROM crawl_archive_payloads WHERE archive_id = ? ORDER BY seq"


@dataclass(frozen=True)
class ArchiveWriteOutcome:
    """Row counts one archive write committed: written, skipped duplicates, and deleted."""

    written: int = 0
    skipped: int = 0
    deleted: int = 0


class ArchiveSink(Protocol):
    """Internal payload-bytes seam: caller owns serialization, connection and transaction."""

    def append_pages(
        self, conn: sqlite3.Connection, archive_id: str, pages: _PageBatch
    ) -> ArchiveWriteOutcome: ...

    def replace_pages(
        self, conn: sqlite3.Connection, archive_id: str, pages: _PageBatch
    ) -> ArchiveWriteOutcome: ...

    def delete_archive(self, conn: sqlite3.Connection, archive_id: str) -> ArchiveWriteOutcome: ...

    def read_page(self, conn: sqlite3.Connection, archive_id: str, seq: int) -> bytes | None: ...

    def read_pages(self, conn: sqlite3.Connection, archive_id: str) -> list[tuple[int, bytes]]: ...


def _validated_seq(seq: object) -> int:
    if not isinstance(seq, int) or isinstance(seq, bool):
        raise WriteRejected(f"archive sink seq must be an int: {seq!r}")
    if seq < 0 or seq >= INT64_EXCLUSIVE_BOUND:
        raise WriteRejected(f"archive sink seq is outside the SQLite integer range: {seq!r}")
    return seq


def _validated_payload(payload: object) -> bytes:
    if not isinstance(payload, bytes):
        raise WriteRejected(f"archive sink payload must be bytes, not {type(payload).__name__}")
    return payload


def _validated_pages(pages: _PageBatch, *, reject_duplicates: bool) -> tuple[tuple[int, bytes], ...]:
    validated: list[tuple[int, bytes]] = []
    seen: set[int] = set()
    for seq, payload in pages:
        checked_seq = _validated_seq(seq)
        checked_payload = _validated_payload(payload)
        if reject_duplicates and checked_seq in seen:
            raise WriteRejected(f"archive sink replace_pages repeated duplicate seq {checked_seq}")
        seen.add(checked_seq)
        validated.append((checked_seq, checked_payload))
    return tuple(validated)


def _stored_blob(value: object, archive_id: str, seq: object) -> bytes:
    if not isinstance(value, bytes):
        raise ReadRejected(
            f"archive payload for archive_id={archive_id!r} seq={seq!r} is not a BLOB: {type(value).__name__}"
        )
    return value


def _stored_seq(value: object, archive_id: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ReadRejected(f"archive sequence for archive_id={archive_id!r} is not an integer: {value!r}")
    return value


class SQLiteArchiveSink:
    """Default durable payload sink: writes join caller txn, reads open txn_read, owns no connection."""

    def append_pages(
        self,
        conn: sqlite3.Connection,
        archive_id: str,
        pages: _PageBatch,
    ) -> ArchiveWriteOutcome:
        """Insert unseen sequences first-wins; duplicate sequences skip without rewriting rows."""
        with in_txn(conn):
            validated = _validated_pages(pages, reject_duplicates=False)
            written = 0
            skipped = 0
            for seq, payload in validated:
                cursor = conn.execute(_APPEND_SQL, (archive_id, seq, payload))
                if cursor.rowcount == 1:
                    written += 1
                else:
                    skipped += 1
        return ArchiveWriteOutcome(written=written, skipped=skipped, deleted=0)

    def replace_pages(
        self,
        conn: sqlite3.Connection,
        archive_id: str,
        pages: _PageBatch,
    ) -> ArchiveWriteOutcome:
        """Delete one archive's rows and insert the replacement batch in the same transaction."""
        with in_txn(conn):
            validated = _validated_pages(pages, reject_duplicates=True)
            deleted = conn.execute(_DELETE_SQL, (archive_id,)).rowcount
            conn.executemany(_REPLACE_SQL, [(archive_id, seq, payload) for seq, payload in validated])
        return ArchiveWriteOutcome(written=len(validated), skipped=0, deleted=deleted)

    def delete_archive(self, conn: sqlite3.Connection, archive_id: str) -> ArchiveWriteOutcome:
        """Delete one archive's rows and report the removed count."""
        with in_txn(conn):
            deleted = conn.execute(_DELETE_SQL, (archive_id,)).rowcount
        return ArchiveWriteOutcome(written=0, skipped=0, deleted=deleted)

    def read_page(self, conn: sqlite3.Connection, archive_id: str, seq: int) -> bytes | None:
        """Read one payload blob under txn_read, or None when the sequence is absent."""
        with txn_read(conn, owner="archive_sink.read_page"):
            row = conn.execute(_READ_PAGE_SQL, (archive_id, seq)).fetchone()
        if row is None:
            return None
        return _stored_blob(row[0], archive_id, seq)

    def read_pages(self, conn: sqlite3.Connection, archive_id: str) -> list[tuple[int, bytes]]:
        """Read every payload blob for one archive in ascending sequence order."""
        with txn_read(conn, owner="archive_sink.read_pages"):
            rows = conn.execute(_READ_PAGES_SQL, (archive_id,)).fetchall()
        return [
            (_stored_seq(seq, archive_id), _stored_blob(payload, archive_id, seq)) for seq, payload in rows
        ]
