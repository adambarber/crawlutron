"""Job store: the single connection and lock over crawl-job persistence."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from crawlutron.admission.policy import PolicyLike, PolicyTier, read_policy
from crawlutron.safety.json_safe import ParseRefused
from crawlutron.service.effects import EffectContainer
from crawlutron.storage.coordination_store import atwin
from crawlutron.storage.ids import new_job_id
from crawlutron.storage.job_store_admission import RowAdmission, admit_row
from crawlutron.storage.migrations import StoreSchema
from crawlutron.storage.safe_db import (
    in_txn,
    txn_read,
    txn_write,
    wal_checkpoint,
)
from crawlutron.storage.sqlite_store import (
    bind_conn_lifecycle,
    connect_store,
    connection_data_version,
    process_lock,
    store_lock_key,
)
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl

from . import job_store_lease as _lease
from .job_store_accumulators import JobAccumulators
from .job_store_collections import (
    TERMINAL_STATUSES,
    Expected,
    FrontierEntry,
    JobKind,
    JobStatus,
    OrderedUrlSet,
    job_max_pages,
)
from .job_store_lease import DEFAULT_JOB_CLAIM_SECONDS, JobLease, claim_stamp
from .job_store_list import read_job_list
from .job_store_read import (
    JOB_STATUS_PROJECTION,
    JobStatusView,
    normalize_job_state,
    owner_statement,
    read_row_state_for_caller,
    row_to_state,
    status_row,
    warn_job_load_corrupt,
)
from .job_store_reap import JobReap
from .job_store_state import (
    _UPSERT_JOB_ROW_SQL,
    CrawlJobState,
    _create_job,
    _job_row_params,
)

_DEFAULT_CONTAINER = EffectContainer()


_ROW_COLUMNS = (
    "SELECT job_id, kind, owner, root_url, policy, status, created_at, updated_at, error, "
    "stats, in_flight, transient_retries, claimed_by, claimed_at, generation, "
    "policy_manifest FROM crawl_jobs"
)


def _fetch_owner_row(
    conn: sqlite3.Connection, statement: str, params: tuple[object, ...]
) -> sqlite3.Row | None:
    """One owner-filtered row fetch: execute and fetchone, None on miss.
    Reentrant txn_read: callers already in txn_read join the outer snapshot;
    callers with no door (``_has_job_row``) get one here.
    """
    with txn_read(conn, owner="job_store._fetch_owner_row"):
        return conn.execute(statement, params).fetchone()


logger = logging.getLogger(__name__)

#: The admitted batch seeded at a single-shot job's birth (None = single URL).
type _Batch = list[FrontierEntry] | None


# set_status SQL is built in job_store_lease for file-size budget.


__all__ = [
    "CrawlJobState",
    "DEFAULT_JOB_CLAIM_SECONDS",
    "Expected",
    "FrontierEntry",
    "JobKind",
    "JobStatus",
    "JobStatusView",
    "JobStore",
    "OrderedUrlSet",
    "TERMINAL_STATUSES",
    "job_max_pages",
    "normalize_job_state",
]


class _JobStoreQueries:
    """The store's read and bounded-query seams, kept out of the class budget."""

    _conn: sqlite3.Connection
    _lock: threading.RLock
    _accumulators: JobAccumulators
    _host_policy: HostPolicy
    tier: PolicyTier
    _read_row: Callable[..., CrawlJobState | None]

    def _read_collections(
        self, row: sqlite3.Row, *, with_accumulators: bool, frontier_limit: int | None = None
    ) -> CrawlJobState:
        """Collections read under the lock; both loaders share this atomic hold."""
        with self._lock:
            visited = self._accumulators.read_visited(row["job_id"]) if with_accumulators else []
            results = self._accumulators.read_results(row["job_id"]) if with_accumulators else []
            counts = None if with_accumulators else self._accumulators.collection_counts(row["job_id"])
            frontier, frontier_total = self._accumulators.read_frontier(row["job_id"], limit=frontier_limit)
        job = row_to_state(
            row,
            visited=visited,
            results=results,
            frontier=frontier,
            host_policy=self._host_policy,
            tier=self.tier,
        )
        if frontier_total is not None:
            job.frontier_windowed = True
            job.frontier_total = frontier_total
            # Captured once: the passes of one batch grow the list, and a
            # per-pass recount would pin the bounded depth at this count.
            job.frontier_offset = max(0, frontier_total - len(frontier))
        if counts is not None:
            job.collections_delta = True
            job.visited_total = counts[0]
        self._accumulators.remember_loaded_frontier(job)
        return job

    def _after_terminal(self, job_id: str) -> None:
        self._accumulators._forget(job_id)

    def _known_among(self, job_id: str, urls: Iterable[str]) -> set[str]:
        with self._lock:
            return self._accumulators.known_among(job_id, urls)

    def _occupied_count(self, job_id: str, extra_urls: Iterable[str]) -> int:
        with self._lock:
            return self._accumulators.occupied_count(job_id, extra_urls)

    def _claim_state(self, job_id: str) -> CrawlJobState | None:
        """The claim's state-only read: row, counters and counts, no history."""
        return self._read_row(job_id, with_accumulators=False, frontier_limit=0)

    aknown_among = atwin(_known_among)
    aoccupied_count = atwin(_occupied_count)
    aclaim_state = atwin(_claim_state)


class JobStore(_JobStoreQueries, JobReap, JobLease):
    def __init__(
        self,
        db_path: str | Path,
        *,
        policy: HostPolicy,
        tier: PolicyTier,
        row_to_job: Callable[..., CrawlJobState] | None = None,
        container: EffectContainer | None = None,
    ):
        self.db_path = Path(db_path)
        self._host_policy = policy
        self.tier = tier
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn, memory_name = connect_store(
            self.db_path,
            schema=StoreSchema.CRAWL_JOBS,
            companions=(StoreSchema.COORDINATION_SYNC_SLOTS, StoreSchema.ARCHIVES),
        )
        # The lease predicates read a stamp through one SQL function, whose truth
        # the reader shares: an undatable stamp is infinitely old, never fresh.
        self._conn.create_function("claim_stamp", 1, claim_stamp, deterministic=True)
        self.lock_key = store_lock_key(self.db_path, memory_name)
        self._lock_token = object()
        self._lock = process_lock(self.lock_key, token=self._lock_token)
        self._conn.row_factory = sqlite3.Row
        self._lifecycle = bind_conn_lifecycle(self, lock_key=self.lock_key, lock_token=self._lock_token)
        self._row_to_job_factory: Callable[..., CrawlJobState] | None = row_to_job
        self._container = container or _DEFAULT_CONTAINER
        self._accumulators = JobAccumulators(self._conn, host_policy=self._host_policy)

    def _row_to_job(self, row: sqlite3.Row, *, with_accumulators: bool = True) -> CrawlJobState:
        """One row read through the declared record; the frontier always loads."""
        return self._read_collections(row, with_accumulators=with_accumulators)

    def create(
        self,
        root_url: str,
        policy: PolicyLike,
        *,
        owner: str = "",
        job_id: str | None = None,
        admission: RowAdmission | None = None,
    ) -> CrawlJobState:
        canonical_root = NormalizedUrl(root_url, policy=self._host_policy)
        return _create_job(
            self,
            job_id or new_job_id(),
            JobKind.WHOLE_SITE,
            canonical_root.raw,
            read_policy(policy, self.tier),
            frontier=[FrontierEntry(url=canonical_root, depth=0)],
            owner=owner,
            admission=admission,
        )

    def create_single_shot(
        self,
        job_id: str,
        root_url: str,
        policy: PolicyLike,
        *,
        owner: str = "",
        frontier: _Batch = None,
        admission: RowAdmission | None = None,
    ) -> CrawlJobState:
        return _create_job(
            self,
            job_id,
            JobKind.SINGLE_SHOT,
            str(NormalizedUrl(root_url, policy=self._host_policy)),
            read_policy(policy, self.tier),
            frontier=frontier,
            owner=owner,
            admission=admission,
        )

    def save(self, job: CrawlJobState) -> bool:
        """Persist one job; False means the row's generation fence refused this write."""
        with self._lock:
            return self._persist(job)

    def _persist(self, job: CrawlJobState, *, admission: RowAdmission | None = None) -> bool:
        """Write the row and child tables; False means the fence refused the row.

        Refused rows leave child tables untouched; admission counts inside this transaction.
        """
        with self._accumulators.transaction(job):
            with txn_write(self._conn, owner="job_store.save"):
                if not self._may_write(job):
                    return False
                if admission is not None:
                    admit_row(self._conn, admission, job.owner, job_id=job.job_id)
                version = connection_data_version(self._conn)
                job.updated_at = time.time()
                applied = self._conn.execute(_UPSERT_JOB_ROW_SQL, _job_row_params(job)).rowcount == 1
                if applied:
                    self._accumulators.append(job)
                    # Seeded inside the commit: a refused commit drops it with the rest
                    # of the attempt, so a retry cannot read it as a landed write.
                    self._accumulators._seed_version(job.job_id, version)
            # Reached only once the transaction committed: the generation is the
            # in-memory half of the row write, so a rollback leaves it untouched.
            if applied:
                job.generation += 1
                if job.collections_delta:
                    job.results.clear()
                    job.visited.clear()
            return applied

    def _may_write(self, job: CrawlJobState) -> bool:
        """Whether this save may touch the row: a live row, or the job's first write.

        An absent row is either a job never written or one already reaped; the
        job's generation tells them apart, so a stale save cannot resurrect a reap.
        """
        with in_txn(self._conn):
            row = self._conn.execute(
                "SELECT deleted_at FROM crawl_jobs WHERE job_id = ?", (job.job_id,)
            ).fetchone()
        if row is None:
            return job.generation == 0
        return row["deleted_at"] is None

    def set_status(
        self,
        job_id: str,
        new: JobStatus,
        *,
        expected: Expected,
        error: str | None = None,
        claimed_by: str | None = None,
        claim_now: float | None = None,
        clear_claim: bool = False,
        require_owner: bool = False,
        claim_seconds: float = DEFAULT_JOB_CLAIM_SECONDS,
    ) -> bool:
        with self._lock:
            applied = _lease.set_status(
                self._conn,
                self._lock,
                job_id,
                new,
                expected=expected,
                error=error,
                claimed_by=claimed_by,
                claim_now=claim_now,
                claim_seconds=claim_seconds,
                require_owner=require_owner,
                clear_claim=clear_claim,
            )
            if applied and new in TERMINAL_STATUSES:
                self._after_terminal(job_id)
            return applied

    def load(self, job_id: str) -> CrawlJobState | None:
        return self._read_row(job_id, with_accumulators=True)

    def reload_state(self, job_id: str, *, frontier_limit: int | None = None) -> CrawlJobState | None:
        """Re-read a job's row for a resumed tick; ``frontier_limit`` reads only the head."""
        return self._read_row(job_id, with_accumulators=False, frontier_limit=frontier_limit)

    def _read_row(
        self,
        job_id: str,
        *,
        with_accumulators: bool,
        owner: str | None = None,
        frontier_limit: int | None = None,
    ) -> CrawlJobState | None:
        statement, params = owner_statement(_ROW_COLUMNS, True, "", owner)
        try:
            with self._lock:
                with txn_read(self._conn, owner="job_store.read_row"):
                    row = _fetch_owner_row(self._conn, statement, (job_id, *params))
                    if row is None:
                        return None
                    factory = self._row_to_job_factory
                    if factory is None:
                        return self._read_collections(
                            row, with_accumulators=with_accumulators, frontier_limit=frontier_limit
                        )
                    return factory(row, self._row_to_job, with_accumulators=with_accumulators)
        # A TypeError is a read-path bug, not row corruption: it propagates.
        except (ParseRefused, ValueError) as exc:
            warn_job_load_corrupt(job_id, exc)
            return None

    def load_for_caller(self, job_id: str, caller_id: str) -> CrawlJobState | None:
        return self._read_row(job_id, with_accumulators=True, owner=caller_id)

    def row_state_for_caller(self, job_id: str, caller_id: str) -> CrawlJobState | None:
        """Owner-scoped row-only read: policy, stats and manifest without accumulator tables."""
        with self._lock:
            return read_row_state_for_caller(
                self._conn,
                job_id,
                caller_id,
                host_policy=self._host_policy,
                tier=self.tier,
            )

    def delete(self, job_id: str) -> bool:
        return self._tombstone_row(
            job_id,
            "UPDATE crawl_jobs SET deleted_at = ?, updated_at = ? WHERE job_id = ? AND deleted_at IS NULL",
            (job_id,),
        )

    def delete_for_caller(self, job_id: str, caller_id: str) -> bool:
        return self._tombstone_row(
            job_id,
            "UPDATE crawl_jobs SET deleted_at = ?, updated_at = ? "
            "WHERE job_id = ? AND owner = ? AND deleted_at IS NULL",
            (job_id, caller_id),
        )

    def list_jobs(
        self, statuses: tuple[str, ...] = (), *, limit: int | None = None, offset: int = 0
    ) -> list[JobStatusView]:
        """Only rows in ``statuses`` when given: the filter is SQL, never a scan."""
        with self._lock:
            return read_job_list(self._conn, None, statuses, limit=limit, offset=offset)

    def list_for_caller(
        self, caller_id: str, *, limit: int | None = None, offset: int = 0
    ) -> list[JobStatusView]:
        with self._lock:
            return read_job_list(self._conn, caller_id, limit=limit, offset=offset)

    def count_jobs(self) -> int:
        return self._count_jobs(None)

    def count_for_caller(self, caller_id: str) -> int:
        return self._count_jobs(caller_id)

    def _count_jobs(self, owner: str | None) -> int:
        with self._lock:
            statement, params = owner_statement("SELECT count(*) FROM crawl_jobs", False, "", owner)
            with txn_read(self._conn, owner="job_store._count_jobs"):
                row = self._conn.execute(statement, params).fetchone()
        return int(row[0])

    def status_row(self, job_id: str) -> JobStatusView | None:
        return self._read_status_row(job_id, None)

    def status_for_caller(self, job_id: str, caller_id: str) -> JobStatusView | None:
        return self._read_status_row(job_id, caller_id)

    def _read_status_row(self, job_id: str, owner: str | None) -> JobStatusView | None:
        with self._lock:
            statement, params = owner_statement(JOB_STATUS_PROJECTION, True, "", owner)
            row = _fetch_owner_row(self._conn, statement, (job_id, *params))
            if row is None:
                return None
        return status_row(row)

    def exists(self, job_id: str) -> bool:
        return self._has_job_row(job_id, None)

    def exists_for_caller(self, job_id: str, caller_id: str) -> bool:
        return self._has_job_row(job_id, caller_id)

    def active_count_for_caller(self, caller_id: str) -> int:
        """Live owned rows, PENDING and RUNNING, never terminal: caller backpressure.

        Queued async crawls are RUNNING (the claim precedes the semaphore, #1782)
        and PENDING is accepted work, so leaving either out unbounds the queue.
        """
        with self._lock:
            with txn_read(self._conn, owner="job_store.active_count_for_caller"):
                row = self._conn.execute(
                    "SELECT count(*) FROM crawl_jobs WHERE owner = ?"
                    " AND status IN (?, ?) AND deleted_at IS NULL",
                    (caller_id, JobStatus.PENDING.value, JobStatus.RUNNING.value),
                ).fetchone()
        return int(row[0])

    def _has_job_row(self, job_id: str, owner: str | None) -> bool:
        with self._lock:
            statement, params = owner_statement("SELECT 1 FROM crawl_jobs", True, "", owner)
            row = _fetch_owner_row(self._conn, statement, (job_id, *params))
        return row is not None

    def close(self) -> None:
        """Close the connection once; a repeat close is a no-op and releases nothing twice."""
        with self._lock:
            lifecycle, self._lifecycle = self._lifecycle, None
            if lifecycle is not None:
                lifecycle.close_explicit()

    def checkpoint(self) -> tuple[int, int, int]:
        """Truncate the WAL under the store's own lock; a busy checkpoint raises."""
        with self._lock:
            return wal_checkpoint(self._conn)

    async def asave(self, job: CrawlJobState) -> bool:
        return await self._container.db_write(lambda: self.save(job), owner="job_store.save")

    async def adelete(self, job_id: str) -> bool:
        return await self._container.db_write(lambda: self.delete(job_id), owner="job_store.delete")

    acreate = atwin(create)
    acreate_single_shot = atwin(create_single_shot)
    aset_status = atwin(set_status)
    aload = atwin(load)
    aload_for_caller = atwin(load_for_caller)
    arow_state_for_caller = atwin(row_state_for_caller)
    areload_state = atwin(reload_state)
    adelete_for_caller = atwin(delete_for_caller)
    alist_jobs = atwin(list_jobs)
    alist_for_caller = atwin(list_for_caller)
    acount_jobs = atwin(count_jobs)
    acount_for_caller = atwin(count_for_caller)
    astatus = atwin(status_row)
    astatus_for_caller = atwin(status_for_caller)
    aexists = atwin(exists)
    aexists_for_caller = atwin(exists_for_caller)
    aactive_count_for_caller = atwin(active_count_for_caller)
    aclaim_running = atwin(JobLease.claim_running)
    arenew_job_claim = atwin(JobLease.renew_job_claim)
    arelease_job_claim = atwin(JobLease.release_job_claim)
    arunning_claim = atwin(JobLease.running_claim)
    ais_job_claim_fresh = atwin(JobLease.is_job_claim_fresh)
    aretire_orphan_running = atwin(JobLease.retire_orphan_running)
