"""Tombstone and reap SQL for ``crawl_jobs``: a mixin ``JobStore`` inherits.

A delete is a tombstone (``deleted_at``), so a late save cannot resurrect the
row; reaping finally removes rows and their accumulators.
"""

from __future__ import annotations

import sqlite3
import threading
import time

from crawlutron.storage.job_store_accumulators import JobAccumulators
from crawlutron.storage.job_store_collections import TERMINAL_STATUSES
from crawlutron.storage.safe_db import in_txn, txn_write


class JobReap:
    """The tombstone-and-reap contract over a store's connection and lock."""

    _conn: sqlite3.Connection
    _lock: threading.RLock
    _accumulators: JobAccumulators

    def _tombstone_row(self, job_id: str, statement: str, params: tuple[object, ...]) -> bool:
        with self._lock:
            with txn_write(self._conn, owner="job_store.tombstone"):
                if self._is_tombstoned(job_id):
                    return False
                cur = self._conn.execute(statement, (time.time(), time.time(), *params))
                if cur.rowcount != 1:
                    return False
                self._accumulators.delete(job_id)
        return True

    def _is_tombstoned(self, job_id: str) -> bool:
        with self._lock:
            with in_txn(self._conn):
                row = self._conn.execute(
                    "SELECT 1 FROM crawl_jobs WHERE job_id = ? AND deleted_at IS NOT NULL", (job_id,)
                ).fetchone()
        return row is not None

    def reap_tombstones(self, *, grace_seconds: float, now: float) -> int:
        """Reclaim tombstones past grace, cascading their accumulators.

        Younger than grace: left untouched; idempotent deletes stay safe.
        """
        cutoff = now - max(0.0, float(grace_seconds))
        return self._reap_rows(
            "SELECT job_id FROM crawl_jobs WHERE deleted_at IS NOT NULL AND deleted_at < ?",
            (cutoff,),
            owner="job_store.reap_tombstones",
        )

    def reap_terminal_jobs(self, *, retention_seconds: float, now: float) -> int:
        """Delete terminal rows past retention, cascading their accumulators.

        Live rows survive at any age, and an unknown ``updated_at`` is never
        read as age; tombstones stay with `reap_tombstones` and its own grace.
        """
        # One equality predicate per declared status, read from the declaration
        # at call time: a status that cannot be rendered cannot be misbound either.
        cutoff = now - max(0.0, float(retention_seconds))
        reclaimed = 0
        for status in TERMINAL_STATUSES:
            reclaimed += self._reap_rows(
                "SELECT job_id FROM crawl_jobs"
                " WHERE status = ? AND updated_at IS NOT NULL"
                " AND updated_at < ? AND deleted_at IS NULL",
                (status.value, cutoff),
                owner="job_store.reap_terminal_jobs",
            )
        return reclaimed

    def _reap_rows(self, statement: str, params: tuple, *, owner: str) -> int:
        """Delete every row the select names, plus accumulators; return the count."""
        with self._lock:
            with txn_write(self._conn, owner=owner):
                rows = self._conn.execute(statement, params).fetchall()
                for row in rows:
                    job_id = row["job_id"]
                    self._conn.execute("DELETE FROM crawl_jobs WHERE job_id = ?", (job_id,))
                    self._accumulators.delete(job_id)
                return len(rows)

    def reap_orphan_accumulators(self) -> int:
        """Delete accumulator rows whose job_id is absent from crawl_jobs."""
        total = 0
        with self._lock:
            with txn_write(self._conn, owner="job_store.reap_orphan_accumulators"):
                for sql in (
                    'DELETE FROM "crawl_job_results" WHERE job_id NOT IN (SELECT job_id FROM crawl_jobs)',
                    'DELETE FROM "crawl_job_visited" WHERE job_id NOT IN (SELECT job_id FROM crawl_jobs)',
                    'DELETE FROM "crawl_job_frontier" WHERE job_id NOT IN (SELECT job_id FROM crawl_jobs)',
                ):
                    cur = self._conn.execute(sql)
                    total += cur.rowcount
        return total
