"""The append-only collections' write path: page history and the visited set.

Both write only a tail above a live high-water mark; the queue and the
table-trust seam stay in ``job_store_accumulators``.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import islice
from typing import TYPE_CHECKING

from crawlutron.safety.json_safe import dump_json
from crawlutron.storage.safe_db import in_txn

if TYPE_CHECKING:
    from .job_store_accumulators import JobAccumulators
    from .job_store_state import CrawlJobState


def _json(value) -> str:
    return dump_json(value, separators=(",", ":"))


def _last_item_digest(accumulators: JobAccumulators, items: list) -> str:
    """Content identity of the final row: a whole-list replacement is seen."""
    return accumulators._digest(items[-1]) if items else ""


def _unchanged_since_save(accumulators: JobAccumulators, job_id: str, collection: str, items: list) -> bool:
    """True when our own last save is still the table's truth and nothing grew."""
    if accumulators._own_version.get(job_id) != accumulators._data_version():
        return False
    shape = accumulators._saved_shape.get((job_id, collection))
    if shape is None or shape[0] != len(items):
        return False
    return shape[1] == _last_item_digest(accumulators, items)


def _remember_shape(accumulators: JobAccumulators, job_id: str, collection: str, items: list) -> None:
    accumulators._saved_shape[(job_id, collection)] = (
        len(items),
        _last_item_digest(accumulators, items),
    )


def _table_already_holds(
    accumulators: JobAccumulators, job_id: str, collection: str, items: list, full_digest: str
) -> bool:
    """True when the persisted table already holds exactly ``items``, and say so."""
    if not accumulators._content_full_matches(job_id, collection, full_digest, expected_count=len(items)):
        return False
    accumulators._record_content(job_id, collection, len(items), accumulators._digest([]), full_digest)
    _remember_shape(accumulators, job_id, collection, items)
    return True


def _foreign_commit(accumulators: JobAccumulators, job_id: str) -> bool:
    """True when a foreign commit moved the data_version since our last write."""
    return accumulators._own_version.get(job_id) != accumulators._data_version()


def _results_table_consistent(accumulators: JobAccumulators, job_id: str, results: Sequence[object]) -> bool:
    """Whether the persisted table is an exact prefix of the live history."""
    table_count = accumulators._table_count(job_id, "results")
    if table_count == 0:
        return True
    if table_count > len(results):
        return accumulators._table_matches(job_id, "results", results, require_exact=False)
    return accumulators._table_matches(job_id, "results", results[:table_count], require_exact=True)


def _delta_append_results(accumulators: JobAccumulators, job: CrawlJobState) -> None:
    """Runner delta mode: append only this tick's pages at the table high-water."""
    if not job.results:
        return
    persisted = _max_seq_plus_one(accumulators, job.job_id)
    with in_txn(accumulators._conn):
        accumulators._conn.executemany(
            'INSERT OR IGNORE INTO "crawl_job_results" (job_id, seq, payload) VALUES (?, ?, ?)',
            ((job.job_id, seq, _json(result)) for seq, result in enumerate(job.results, start=persisted)),
        )


def _delta_append_visited(accumulators: JobAccumulators, job: CrawlJobState) -> None:
    """Runner delta mode: insert only the newly visited URLs and recount."""
    if not job.visited:
        return
    with in_txn(accumulators._conn):
        accumulators._conn.executemany(
            'INSERT OR IGNORE INTO "crawl_job_visited" (job_id, url) VALUES (?, ?)',
            ((job.job_id, url.raw) for url in job.visited),
        )
        job.visited_total = accumulators._table_count(job.job_id, "visited")
    job.visited_mark = job.visited_total


def _max_seq_plus_one(accumulators: JobAccumulators, job_id: str) -> int:
    """The results high-water mark: one past the highest persisted ``seq``."""
    with in_txn(accumulators._conn):
        row = accumulators._conn.execute(
            'SELECT max(seq) FROM "crawl_job_results" WHERE job_id = ?', (job_id,)
        ).fetchone()
    return 0 if row["max(seq)"] is None else row["max(seq)"] + 1


def append_results(accumulators: JobAccumulators, job: CrawlJobState) -> None:
    """Insert only pages this batch added, keyed off the table's high-water mark."""
    job_id = job.job_id
    if job.collections_delta:
        _delta_append_results(accumulators, job)
        return
    results = job.results
    if _unchanged_since_save(accumulators, job_id, "results", results):
        return
    foreign = _foreign_commit(accumulators, job_id)
    persisted = _max_seq_plus_one(accumulators, job_id)
    tail = results[persisted:]
    tail_digest = accumulators._digest(tail)

    if persisted < len(results):
        # Growth: digest only the new tail (O(new rows)).
        if accumulators._content_matches(job_id, "results", persisted, tail_digest):
            # No-op: the tail is already persisted. Keep the stored full digest.
            _remember_shape(accumulators, job_id, "results", results)
            return
        if foreign and not _results_table_consistent(accumulators, job_id, results):
            with in_txn(accumulators._conn):
                accumulators._conn.execute('DELETE FROM "crawl_job_results" WHERE job_id = ?', (job_id,))
            persisted = 0
    else:
        # Ambiguous: tail empty -- no-op and same-length replacement look
        # identical to mark + tail; whole-collection digest tie-breaks.
        full_digest = accumulators._digest(results)
        if _table_already_holds(accumulators, job_id, "results", results, full_digest):
            return
        if foreign and accumulators._table_count(job_id, "results") > len(results):
            # Peer appended rows: an unchanged save no-ops only when our history
            # is an exact prefix of the table, so peer rows survive.
            if accumulators._table_matches(job_id, "results", results, require_exact=False):
                _remember_shape(accumulators, job_id, "results", results)
                return
    if persisted >= len(results):
        # Shrank or same-length replacement: resync so the table matches exactly.
        with in_txn(accumulators._conn):
            accumulators._conn.execute('DELETE FROM "crawl_job_results" WHERE job_id = ?', (job_id,))
        persisted = 0
    with in_txn(accumulators._conn):
        accumulators._conn.executemany(
            'INSERT OR IGNORE INTO "crawl_job_results" (job_id, seq, payload) VALUES (?, ?, ?)',
            ((job_id, seq, _json(result)) for seq, result in enumerate(results[persisted:], start=persisted)),
        )
    accumulators._record_content(job_id, "results", len(results), accumulators._digest([]), None)
    _remember_shape(accumulators, job_id, "results", results)


def append_visited(accumulators: JobAccumulators, job: CrawlJobState) -> None:
    """Insert only the visited tail not yet sent, keyed off the visited_mark."""
    job_id = job.job_id
    if job.collections_delta:
        _delta_append_visited(accumulators, job)
        return
    if _unchanged_since_save(accumulators, job_id, "visited", list(job.visited)):
        return
    mark = job.visited_mark
    tail_urls = [url.raw for url in islice(job.visited, mark, None)]
    tail_digest = accumulators._digest(tail_urls)

    skip_write = False
    if mark > len(job.visited):
        # The set shrank below the mark (retry-requeue discard) resyncs,
        # and INSERT OR IGNORE stays: the ignore is the cross-process guard.
        with in_txn(accumulators._conn):
            accumulators._conn.execute('DELETE FROM "crawl_job_visited" WHERE job_id = ?', (job_id,))
        job.visited_mark = 0
        mark = 0
    elif mark == len(job.visited):
        # Tail empty: no-op or same-length replacement → full-digest tie-break.
        full_digest = accumulators._digest([url.raw for url in job.visited])
        if _table_already_holds(accumulators, job_id, "visited", list(job.visited), full_digest):
            # Content identical to the persisted table: nothing to write.
            job.visited_mark = len(job.visited)
            return
        # Same-length replacement: resync.
        with in_txn(accumulators._conn):
            accumulators._conn.execute('DELETE FROM "crawl_job_visited" WHERE job_id = ?', (job_id,))
        mark = 0
    elif accumulators._content_matches(job_id, "visited", mark, tail_digest):
        # Growth tail already persisted: nothing to write.
        skip_write = True
    if not skip_write:
        with in_txn(accumulators._conn):
            accumulators._conn.executemany(
                'INSERT OR IGNORE INTO "crawl_job_visited" (job_id, url) VALUES (?, ?)',
                ((job_id, url.raw) for url in islice(job.visited, mark, None)),
            )
    job.visited_mark = len(job.visited)
    accumulators._record_content(job_id, "visited", len(job.visited), accumulators._digest([]), None)
    _remember_shape(accumulators, job_id, "visited", list(job.visited))
