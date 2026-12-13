"""One crawl job's accumulators: page history, visited set, frontier queue.

Each collection gets its own table so a batch is one INSERT per new row. The
table-trust seam lives here: a skip compares against what the TABLE holds.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from itertools import islice
from typing import TYPE_CHECKING

from crawlutron.models.json_value import JsonValue
from crawlutron.safety.json_safe import dump_json
from crawlutron.storage.safe_db import in_txn, txn_read
from crawlutron.storage.sqlite_store import connection_data_version
from safe_url.host_policy import HostPolicy

from .job_store_append import append_results, append_visited
from .job_store_collections import FrontierEntryDict, FrontierQueue, _entry_priority
from .job_store_table_truth import _stored_frontier_item, _stored_object, _table_row_items

if TYPE_CHECKING:
    from .job_store_state import CrawlJobState

__all__ = ["JobAccumulators"]

# Full-table read SQL per collection for the post-growth no-op tie-break
# when stored full_digest is None (no prior load). Same item shape as live.
_FRONTIER_SELECT = 'SELECT url, depth, priority FROM "crawl_job_frontier" WHERE job_id = ? ORDER BY pos'
#: A batch read takes the queue's head only; LIMIT -1 is SQLite's "no limit".
_FRONTIER_WINDOW_SELECT = (
    'SELECT url, depth, priority FROM "crawl_job_frontier" WHERE job_id = ? ORDER BY pos LIMIT ?'
)
#: The queue's true depth for a bounded gate: index-only, no payload decode.
_FRONTIER_COUNT = 'SELECT count(*) AS n FROM "crawl_job_frontier" WHERE job_id = ?'
_FRONTIER_INSERT = (
    'INSERT OR REPLACE INTO "crawl_job_frontier" (job_id, pos, url, depth, priority) VALUES (?, ?, ?, ?, ?)'
)
_FULL_TABLE_SQL = {
    "results": 'SELECT payload FROM "crawl_job_results" WHERE job_id = ? ORDER BY seq',
    "visited": 'SELECT url FROM "crawl_job_visited" WHERE job_id = ?',
    "frontier": _FRONTIER_SELECT,
}


def _digest_total(value: object) -> object:
    """The digest's input projection: every node carries its type, so it is injective.

    Stored bytes are parsed by the JSON door, which refuses non-finite numbers.
    Scalars render as one tagged text; a container as a tagged list.
    """
    if value is None:
        return "n"
    if isinstance(value, bool):
        return "b1" if value else "b0"
    if isinstance(value, int):
        return f"i{value}"
    if isinstance(value, float):
        return f"f{value!r}"
    if isinstance(value, str):
        return f"s{value}"
    if isinstance(value, dict):
        # Sort by repr: a total, deterministic order across mixed key types
        # (a str key beside a container key has no common comparison).
        pairs = [(_digest_total(key), _digest_total(item)) for key, item in value.items()]
        pairs.sort(key=repr)
        return ["d", *pairs]
    if isinstance(value, (list, tuple)):
        return ["l", *(_digest_total(item) for item in value)]
    return f"s{value!r}"


#: A queue's saved identity: length, content version, and prefix order.
_FrontierIdentity = tuple[int, int | None, int | None]


def _frontier_identity(job: CrawlJobState) -> _FrontierIdentity:
    """The queue's saved identity: length, content version, prefix order."""
    if not isinstance(job.frontier, FrontierQueue):
        return len(job.frontier), None, None
    return len(job.frontier), job.frontier.version, job.frontier.order


def _remember_frontier(accumulators: JobAccumulators, job_id: str, identity: _FrontierIdentity) -> None:
    """Keep the no-op proof only for a tracked queue; an untracked list never skips."""
    if identity[1] is None:
        accumulators._saved_frontier.pop(job_id, None)
    else:
        accumulators._saved_frontier[job_id] = identity


class JobAccumulators:
    """The growing part of a job: page history, visited set and frontier queue."""

    def __init__(self, conn: sqlite3.Connection, *, host_policy: HostPolicy) -> None:
        self._conn = conn
        self._host_policy = host_policy
        # Table-trust digests: (mark, tail_digest, full_digest); re-seeded on
        # data_version change so skips never ride stale memory.
        self._content_digest: dict[str, dict[str, tuple[int, str, str | None]]] = {}
        self._seeded_version: dict[str, int] = {}
        self._table_rows: dict[str, list] = {}
        self._table_rows_job: str | None = None
        self._digest_work_bytes: int = 0
        # No-op proof: our post-commit data_version, plus the saved (len, tail) shape
        # for the append-only collections and the queue's (len, version, order) identity.
        self._own_version: dict[str, int] = {}
        self._saved_shape: dict[tuple[str, str], tuple[int, str]] = {}
        self._saved_frontier: dict[str, _FrontierIdentity] = {}

    def _data_version(self) -> int:
        return connection_data_version(self._conn)

    def _seed_version(self, job_id: str, version: int) -> None:
        """Record the version observed before our write (the no-op proof)."""
        self._own_version[job_id] = version

    def _seed_table_truth(self, job_id: str) -> None:
        """Re-read table content after a foreign commit; reads join the write txn.

        Only the results table has a consumer (the append's prefix check), so
        only it is read: three full table scans per save served one of them.
        """
        version = self._data_version()
        if self._seeded_version.get(job_id) == version:
            return
        with in_txn(self._conn):
            self._table_rows = {
                "results": [
                    _table_row_items("results", row, self._host_policy)
                    for row in self._conn.execute(_FULL_TABLE_SQL["results"], (job_id,)).fetchall()
                ]
            }
        self._table_rows_job = job_id
        self._seeded_version[job_id] = version

    def _digest(self, payload) -> str:
        """A stable content identity for one persisted batch."""
        encoded = dump_json(_digest_total(payload), sort_keys=True).encode()
        self._digest_work_bytes += len(encoded)
        return hashlib.sha256(encoded).hexdigest()

    def digest_work_bytes(self) -> int:
        """Bytes fed to _digest since construction (test hook for the O(batch) pin)."""
        return self._digest_work_bytes

    def _stored(self, job_id: str, collection: str) -> tuple[int, str, str | None] | None:
        """The stored composite, or None / a legacy bare digest (never matches)."""
        stored = self._content_digest.get(job_id, {}).get(collection)
        if not (isinstance(stored, tuple) and len(stored) == 3):
            return None
        return stored

    def _content_matches(self, job_id: str, collection: str, mark: int, tail_digest: str) -> bool:
        """Content-identity seam: true iff the stored (mark, tail_digest) matches."""
        stored = self._stored(job_id, collection)
        return stored is not None and stored[0] == mark and stored[1] == tail_digest

    def _content_full_matches(self, job_id: str, collection: str, full_digest: str) -> bool:
        """Full-digest tie-break for the tail-empty ambiguity."""
        stored = self._stored(job_id, collection)
        if stored is None:
            return False
        if stored[2] is not None:
            return stored[2] == full_digest
        with in_txn(self._conn):
            rows = self._conn.execute(_FULL_TABLE_SQL[collection], (job_id,)).fetchall()
        table_items = [_table_row_items(collection, row, self._host_policy) for row in rows]
        return self._digest(table_items) == full_digest

    def _record_content(
        self,
        job_id: str,
        collection: str,
        mark: int,
        tail_digest: str,
        full_digest: str | None = None,
    ) -> None:
        self._content_digest.setdefault(job_id, {})[collection] = (mark, tail_digest, full_digest)

    def read_results(self, job_id: str) -> list[dict[str, JsonValue]]:
        """The page history, in the order it was crawled."""
        with txn_read(self._conn, owner="job_store_accumulators.read_results"):
            rows = self._conn.execute(
                'SELECT payload FROM "crawl_job_results" WHERE job_id = ? ORDER BY seq', (job_id,)
            ).fetchall()
        payloads = [_stored_object(row["payload"], "results") for row in rows]
        # The loaded page history is already persisted: remember its identity so a
        # fresh process's first save is a no-op instead of a resync.
        self._record_content(job_id, "results", len(payloads), self._digest([]), self._digest(payloads))
        return payloads

    def read_visited(self, job_id: str) -> list[str]:
        with txn_read(self._conn, owner="job_store_accumulators.read_visited"):
            rows = self._conn.execute(
                'SELECT url FROM "crawl_job_visited" WHERE job_id = ?', (job_id,)
            ).fetchall()
        urls = [row["url"] for row in rows]
        # The loaded visited set is already persisted: remember its identity so a
        # fresh process's first save is a no-op instead of a resync.
        self._record_content(job_id, "visited", len(urls), self._digest([]), self._digest(urls))
        return urls

    def read_frontier(
        self, job_id: str, *, limit: int | None = None
    ) -> tuple[list[FrontierEntryDict], int | None]:
        """The outstanding queue in queue order, at most ``limit`` head rows.

        ``limit`` reads only the head window off the ``(job_id, pos)`` index and also
        reports the table's count, so a caller that bounds on queue depth has it.
        """
        limit_value = -1 if limit is None else limit
        with txn_read(self._conn, owner="job_store_accumulators.read_frontier"):
            rows = self._conn.execute(_FRONTIER_WINDOW_SELECT, (job_id, limit_value)).fetchall()
            # A count from the index alone: the queue's depth without the payloads.
            counted = None if limit is None else self._conn.execute(_FRONTIER_COUNT, (job_id,)).fetchone()
        frontier: list[FrontierEntryDict] = [_stored_frontier_item(row, self._host_policy) for row in rows]
        self._record_content(job_id, "frontier", len(frontier), self._digest([]), self._digest(frontier))
        return frontier, None if counted is None else int(counted["n"])

    def append(self, job: CrawlJobState) -> None:
        append_results(self, job)
        append_visited(self, job)
        self._reconcile_frontier(job)

    def delete(self, job_id: str) -> None:
        """Drop a job's history and every in-memory claim about it."""
        with in_txn(self._conn):
            self._conn.execute('DELETE FROM "crawl_job_results" WHERE job_id = ?', (job_id,))
            self._conn.execute('DELETE FROM "crawl_job_visited" WHERE job_id = ?', (job_id,))
            self._conn.execute('DELETE FROM "crawl_job_frontier" WHERE job_id = ?', (job_id,))
        self._forget(job_id)

    def _forget(self, job_id: str) -> None:
        """Drop every in-memory claim about one job: a cache miss is always correct."""
        self._content_digest.pop(job_id, None)
        self._seeded_version.pop(job_id, None)
        self._saved_frontier.pop(job_id, None)
        self._own_version.pop(job_id, None)
        for key in [key for key in self._saved_shape if key[0] == job_id]:
            del self._saved_shape[key]
        if self._table_rows_job == job_id:
            self._table_rows = {}
            self._table_rows_job = None

    @contextmanager
    def transaction(self, job: CrawlJobState) -> Generator[None, None, None]:
        """Bind this save's in-memory proof to the caller's transaction's fate.

        A rolled-back attempt drops the no-op proof and restores the marks and the
        removal log it cleared, so a retry cannot read them as already sent.
        """
        marks = (job.visited_mark, job.frontier_mark, list(job.frontier_removed), job.updated_at)
        was_clear = job.frontier_clear
        try:
            yield
        except BaseException:
            self._forget(job.job_id)
            job.visited_mark, job.frontier_mark, job.updated_at = marks[0], marks[1], marks[3]
            job.frontier_removed[:] = marks[2]
            job.frontier_clear = was_clear
            raise

    def counts_for(self, job_id: str) -> tuple[int, int]:
        """``(visited, results)`` for one job without reading either list."""
        with txn_read(self._conn, owner="job_store_accumulators.counts_for"):
            row = self._conn.execute(
                "SELECT (SELECT count(*) FROM crawl_job_visited WHERE job_id = ?) AS visited,"
                " (SELECT count(*) FROM crawl_job_results WHERE job_id = ?) AS results",
                (job_id, job_id),
            ).fetchone()
        return row["visited"], row["results"]

    def _frontier_tail(self, job: CrawlJobState, mark: int) -> list[FrontierEntryDict]:
        """The queue tail beyond the persisted mark, as items for digesting."""
        return [entry.to_dict() for entry in islice(job.frontier, mark, None)]

    def _frontier_resync(self, job_id: str) -> None:
        """Drop the whole frontier; caller re-inserts from mark 0."""
        with in_txn(self._conn):
            self._conn.execute('DELETE FROM "crawl_job_frontier" WHERE job_id = ?', (job_id,))

    def _frontier_write_tail(self, job_id: str, mark: int, tail: list[FrontierEntryDict]) -> None:
        """Append the frontier tail after the table's current high-water pos."""
        with in_txn(self._conn):
            row = self._conn.execute(
                'SELECT max(pos) AS high FROM "crawl_job_frontier" WHERE job_id = ?', (job_id,)
            ).fetchone()
            high = row["high"]
            start = 0 if high is None else high + 1
            self._conn.executemany(
                # OR REPLACE, not OR IGNORE: a re-inserted identity carries its new
                # priority and position -- the write edge's decision, not the table's.
                _FRONTIER_INSERT,
                (
                    (job_id, pos, entry["url"], entry["depth"], _entry_priority(entry))
                    for pos, entry in enumerate(tail, start=start)
                ),
            )

    def _reconcile_frontier(self, job: CrawlJobState) -> None:
        """Reconcile the live queue against its table rows."""
        job_id = job.job_id
        identity = _frontier_identity(job)
        saved = self._saved_frontier.get(job_id)
        if self._frontier_proof_stands(job, identity, saved):
            return
        mark = self._apply_frontier_delta(job_id, job)
        if mark is None:
            # The clear already emptied the table; the prefix check would delete it
            # a second time, and the empty queue's tail has nothing to append.
            self._record_content(job_id, "frontier", 0, self._digest([]), self._digest([]))
            _remember_frontier(self, job_id, identity)
            return
        if job.frontier_windowed:
            # A windowed prefix is authoritative up to its read: logged pops and tail
            # appends need no digest tie-break or resync, which would cost O(queue).
            self._finish_windowed_frontier(job_id, job, identity, mark)
            return
        self._reconcile_whole_frontier(job_id, job, identity, saved, mark)

    def _frontier_proof_stands(
        self, job: CrawlJobState, identity: _FrontierIdentity, saved: _FrontierIdentity | None
    ) -> bool:
        """Whether the in-memory proof says the table already holds this queue."""
        return (
            identity[1] is not None
            and not job.frontier_removed
            and not job.frontier_clear
            and self._own_version.get(job.job_id) == self._data_version()
            and saved == identity
        )

    def _apply_frontier_delta(self, job_id: str, job: CrawlJobState) -> int | None:
        """Push the queued reform to the table: one DELETE for a clear, else the log."""
        if job.frontier_clear:
            # A whole-queue drop (the page cap) is one DELETE, not a row log: the
            # logged removals are already covered by the table-wide statement.
            job.frontier_removed.clear()
            job.frontier_clear = False
            self._frontier_resync(job_id)
            return None
        with in_txn(self._conn):
            for url in job.frontier_removed:
                self._conn.execute(
                    'DELETE FROM "crawl_job_frontier" WHERE job_id = ? AND url = ?',
                    (job_id, url.raw),
                )
        job.frontier_removed.clear()
        return job.frontier_mark

    def _reconcile_whole_frontier(
        self,
        job_id: str,
        job: CrawlJobState,
        identity: _FrontierIdentity,
        saved: _FrontierIdentity | None,
        mark: int,
    ) -> None:
        """Reconcile a whole-queue reader: the mark must still describe the prefix."""
        if mark < len(job.frontier) and (saved is None or saved[2] != identity[2]):
            # A mutation since our last save may have disturbed the persisted
            # prefix: the tail delta cannot stand. Appends and logged pops keep it.
            self._frontier_resync(job_id)
            mark = 0

        skip_write = False
        if mark > len(job.frontier):
            # The live list shrank below the persisted prefix by a mutation that
            # logged no removal -- a wholesale replacement. Resync, O(queue).
            self._frontier_resync(job_id)
            mark = 0
        elif mark == len(job.frontier):
            # Tail empty: no-op and same-length replacement share mark + tail.
            full_digest = self._digest([entry.to_dict() for entry in job.frontier])
            if self._content_full_matches(job_id, "frontier", full_digest):
                # Content identical to the persisted table: nothing to write.
                job.frontier_mark = len(job.frontier)
                self._record_content(job_id, "frontier", len(job.frontier), self._digest([]), full_digest)
                _remember_frontier(self, job_id, identity)
                return
            # Same-length replacement: resync the whole queue, byte-identical.
            self._frontier_resync(job_id)
            mark = 0
        elif self._content_matches(job_id, "frontier", mark, self._digest(self._frontier_tail(job, mark))):
            # Growth tail already persisted: nothing to write.
            skip_write = True
        if not skip_write:
            # tail is computed AFTER mark adjustment so a resync writes the whole queue.
            self._frontier_write_tail(job_id, mark, self._frontier_tail(job, mark))
        self._record_frontier_saved(job_id, job, identity)

    def _record_frontier_saved(self, job_id: str, job: CrawlJobState, identity: _FrontierIdentity) -> None:
        """Set the mark and record the save's proof once the rows are on disk."""
        job.frontier_mark = len(job.frontier)
        self._record_content(job_id, "frontier", len(job.frontier), self._digest([]), None)
        _remember_frontier(self, job_id, identity)

    def _finish_windowed_frontier(
        self, job_id: str, job: CrawlJobState, identity: _FrontierIdentity, mark: int
    ) -> None:
        """Persist a windowed job's own growth: the tail the tick appended.

        The rows past ``mark`` are this process's only unlogged change, so a shrink
        below the persisted prefix is a replacement and only that resyncs.
        """
        if mark > len(job.frontier):
            self._frontier_resync(job_id)
            mark = 0
        if mark < len(job.frontier):
            self._frontier_write_tail(job_id, mark, self._frontier_tail(job, mark))
        self._record_frontier_saved(job_id, job, identity)

    def remember_loaded_frontier(self, job: CrawlJobState) -> None:
        """Seed the saved identity from a load: the table already holds this queue."""
        identity = _frontier_identity(job)
        _remember_frontier(self, job.job_id, identity)
        if identity[1] is not None:
            self._own_version[job.job_id] = self._data_version()
