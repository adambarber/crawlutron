"""Chunked retention helpers for the result store: fixed-bound chunks and byte eviction."""

from __future__ import annotations

import sqlite3

from crawlutron.storage.safe_db import in_txn, txn_read

#: Fixed upper bound per retained chunk; one response spans ordered chunks.
RESULT_CHUNK_BYTES = 256 * 1024

#: Default total retained-bytes budget for completed crawl responses.
DEFAULT_MAX_TOTAL_BYTES = 512 * 1024 * 1024

_TOTALS_ROW_ID = 1


class ResultTotals:
    """Shared retained byte/entry ledger: every write updates the one row in its txn."""

    @staticmethod
    def adjust(conn: sqlite3.Connection, *, bytes_delta: int, entries_delta: int) -> tuple[int, int]:
        """Apply one delta to the shared ledger row and return the updated totals."""
        with in_txn(conn):
            row = conn.execute(
                "UPDATE result_totals SET total_bytes = total_bytes + ?, entry_count = entry_count + ? "
                "WHERE id = ? RETURNING total_bytes, entry_count",
                (bytes_delta, entries_delta, _TOTALS_ROW_ID),
            ).fetchone()
        total_bytes, entry_count = row
        return int(total_bytes), int(entry_count)

    @staticmethod
    def stored_bytes(conn: sqlite3.Connection, request_id: str) -> int:
        """Characters retained for one result row: legacy payload or its summed chunks."""
        with in_txn(conn):
            row = conn.execute(
                "SELECT CASE WHEN LENGTH(payload) > 0 THEN LENGTH(payload) "
                "ELSE COALESCE((SELECT SUM(LENGTH(payload)) FROM result_chunks "
                "WHERE request_id = ?), 0) END FROM results WHERE request_id = ?",
                (request_id, request_id),
            ).fetchone()
        return 0 if row is None else int(row[0] or 0)

    @staticmethod
    def delete(conn: sqlite3.Connection, request_id: str) -> tuple[int, int] | None:
        """Delete one result row and chunks, returning updated totals or None if absent."""
        with in_txn(conn):
            size = ResultTotals.stored_bytes(conn, request_id)
            _delete_chunks(conn, request_id)
            deleted = conn.execute("DELETE FROM results WHERE request_id = ?", (request_id,)).rowcount == 1
            if deleted:
                return ResultTotals.adjust(conn, bytes_delta=-size, entries_delta=-1)
            return None


def replace_chunks(conn: sqlite3.Connection, request_id: str, blob: str) -> None:
    """Replace one response's ordered chunks with the new serialized blob."""
    with in_txn(conn):
        conn.execute("DELETE FROM result_chunks WHERE request_id = ?", (request_id,))
        pieces = (
            blob[start : start + RESULT_CHUNK_BYTES] for start in range(0, len(blob), RESULT_CHUNK_BYTES)
        )
        conn.executemany(
            "INSERT INTO result_chunks (request_id, chunk_index, payload) VALUES (?, ?, ?)",
            ((request_id, index, piece) for index, piece in enumerate(pieces)),
        )


def _delete_chunks(conn: sqlite3.Connection, request_id: str) -> None:
    """Delete one response's chunks."""
    with in_txn(conn):
        conn.execute("DELETE FROM result_chunks WHERE request_id = ?", (request_id,))


def load_stored_blob(conn: sqlite3.Connection, request_id: str, legacy_payload: str) -> str:
    """Reassemble a response from ordered chunks, or return a legacy single-row payload."""
    if legacy_payload:
        return legacy_payload
    with txn_read(conn, owner="result_chunks.load_stored_blob"):
        rows = conn.execute(
            "SELECT payload FROM result_chunks WHERE request_id = ? ORDER BY chunk_index",
            (request_id,),
        ).fetchall()
    return "".join(str(row[0]) for row in rows)


def delete_result(conn: sqlite3.Connection, request_id: str) -> bool:
    """Delete one response and its chunks; True iff a result row matched."""
    with in_txn(conn):
        return ResultTotals.delete(conn, request_id) is not None


def purge_expired(conn: sqlite3.Connection, cutoff: float) -> int:
    """Delete responses stored before cutoff and their chunks; returns responses reclaimed."""
    with in_txn(conn):
        row = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN LENGTH(r.payload) > 0 THEN LENGTH(r.payload) "
            "ELSE COALESCE((SELECT SUM(LENGTH(c.payload)) FROM result_chunks c "
            "WHERE c.request_id = r.request_id), 0) END), 0), COUNT(*) "
            "FROM results r WHERE r.stored_at < ?",
            (cutoff,),
        ).fetchone()
        total_bytes, count = int(row[0] or 0), int(row[1] or 0)
        conn.execute(
            "DELETE FROM result_chunks WHERE request_id IN "
            "(SELECT request_id FROM results WHERE stored_at < ?)",
            (cutoff,),
        )
        deleted = conn.execute("DELETE FROM results WHERE stored_at < ?", (cutoff,)).rowcount
        if count:
            ResultTotals.adjust(conn, bytes_delta=-total_bytes, entries_delta=-count)
    return deleted


__all__ = [
    "DEFAULT_MAX_TOTAL_BYTES",
    "RESULT_CHUNK_BYTES",
    "ResultTotals",
    "delete_result",
    "load_stored_blob",
    "purge_expired",
    "replace_chunks",
]
