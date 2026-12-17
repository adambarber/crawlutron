"""The crawl-job record and the row's write spelling.

``_job_row_params`` is the only place the record flattens to the store's JSON
spelling; the read side (``job_store_read``) consumes that declared shape.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypedDict

from pydantic import ValidationError

from crawlutron.admission.policy import PolicyTier, read_policy
from crawlutron.admission.policy import stored_policy as _stored_policy
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.policy_manifest import PolicyManifest
from crawlutron.safety.json_safe import dump_json
from crawlutron.storage.safe_db import RowWriteRefused, txn_read
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, admit_or_none

from .job_store_collections import (
    FrontierEntry,
    FrontierEntryDict,
    FrontierQueue,
    JobKind,
    JobStatus,
    OrderedUrlSet,
    _entry_payload,
    _finite_int,
    _PersistedNumericRefused,
    normalize_frontier,
    normalize_visited,
    read_transient_retries,
)
from .job_store_lease import stamp_or_warn

if TYPE_CHECKING:
    from crawlutron.models.json_value import JsonValue

    from .job_store import JobStore
    from .job_store_admission import RowAdmission

_logger = logging.getLogger(__name__)

_STATS_KEYS = ("total_crawled", "total_failed", "cap_truncated", "cap_frontier", "cap_overcommitted")


def _default_stats() -> dict[str, int]:
    return {key: 0 for key in _STATS_KEYS}


def _finite_float(value: object, *, field_name: str, default: float) -> float:
    """A persisted timestamp: a non-finite or uncoercible one reads as ``default``, logged."""
    try:
        number = (
            float(value) if isinstance(value, int | float | str) and not isinstance(value, bool) else math.nan
        )
    except (ValueError, OverflowError):
        number = math.nan
    if not math.isfinite(number):
        _logger.warning("persisted_numeric_corrupt", extra={"field": field_name})
        return default
    return number


def _guarded_int(value: object, *, field_name: str, default: int) -> int:
    """A persisted integer: a bool, non-finite or uncoercible one reads as ``default``, logged."""
    try:
        return _finite_int(value)
    except (TypeError, ValueError):
        _logger.warning("persisted_numeric_corrupt", extra={"field": field_name})
        return default


def _normalized_stats(value: object) -> dict[str, int]:
    stats = _default_stats()
    if isinstance(value, dict):
        for key in (*_STATS_KEYS, "total_discovered"):
            # ``total_discovered`` is reported only when the whole-site runner
            # counted admissions; a stored value is preserved, never seeded zero.
            if key == "total_discovered" and key not in value:
                continue
            raw = value.get(key, 0)
            if isinstance(raw, bool):
                continue
            try:
                stats[key] = _finite_int(raw)
            except _PersistedNumericRefused:
                _logger.warning("persisted_numeric_corrupt", extra={"field": f"stats.{key}"})
            except (TypeError, ValueError):
                continue
    return stats


class CrawlJobRow(TypedDict):
    """The row one load reads, declared field by field.

    The inverse of ``_job_row_params``' write spelling: every ``json.loads``
    column lands here under its declared type, not as an undeclared guess.
    """

    job_id: str
    kind: str
    owner: str
    root_url: str
    policy: dict[str, JsonValue]
    status: str
    frontier: list[FrontierEntryDict]
    visited: list[str]
    results: list[dict[str, JsonValue]]
    created_at: float
    updated_at: float
    error: str | None
    stats: dict[str, int]
    in_flight: list[FrontierEntryDict]
    transient_retries: dict[str, int]
    claimed_by: str | None
    claimed_at: float | None
    generation: int
    policy_manifest: dict[str, JsonValue] | None


def _read_policy_manifest(value: object) -> PolicyManifest | None:
    """Validate a persisted manifest; a corrupt column reads as absent, logged."""
    if value is None:
        return None
    try:
        return PolicyManifest.model_validate(value)
    except ValidationError:
        _logger.warning("persisted_policy_manifest_corrupt")
        return None


def _read_claim_fields(data: CrawlJobRow) -> tuple[str | None, float | None]:
    claimed_by = data.get("claimed_by")
    raw_at = data.get("claimed_at")
    owner = str(claimed_by) if isinstance(claimed_by, str) and claimed_by else None
    at = stamp_or_warn(raw_at, field="claimed_at")
    return owner, at


@dataclass
class CrawlJobState:
    """Persistent state of a crawl job (whole-site or single-shot)."""

    job_id: str
    kind: JobKind = JobKind.WHOLE_SITE
    root_url: str = ""
    owner: str = ""
    # The typed model, kept whole through the live job; only the write edge
    # (``_job_row_params``) flattens it to the store's JSON spelling.
    policy: CrawlPolicy = field(default_factory=CrawlPolicy)
    status: JobStatus = JobStatus.PENDING
    # Runner lease: who owns this RUNNING row and when they last renewed it.
    claimed_by: str | None = None
    claimed_at: float | None = None
    generation: int = 0
    # Whole-site fields (used when kind == WHOLE_SITE)
    frontier: list[FrontierEntry] = field(default_factory=FrontierQueue)
    # The live-only frontier sync: ``frontier_mark`` is the persisted prefix and
    # ``frontier_removed`` names the rows the next persist deletes (loads re-derive both).
    frontier_mark: int = 0
    frontier_removed: list[NormalizedUrl] = field(default_factory=list)
    # A windowed load carries the queue's head, not the queue: a pop is logged.
    frontier_windowed: bool = False
    # The frontier table's count at a windowed read: the window is only the head,
    # so anything bounding on queue depth reads this, not ``len(frontier)``.
    frontier_total: int = 0
    # The rows the loaded list leaves behind, captured at the read; a per-pass
    # recount would hold the depth still while the pass appends.
    frontier_offset: int = 0
    # A whole-queue drop (the page cap) is one DELETE, not a row-by-row removal log.
    frontier_clear: bool = False
    # Insertion-ordered set: the persist delta slices by position; only a
    # stable order makes that sound (see OrderedUrlSet).
    visited: OrderedUrlSet = field(default_factory=OrderedUrlSet)
    # High-water of what this process already sent: 0 on create, len on load
    # -- never the table's count, which a sibling's inserts make lie.
    visited_mark: int = 0
    in_flight: list[FrontierEntry] = field(default_factory=list)
    transient_retries: dict[NormalizedUrl, int] = field(default_factory=dict)  # admitted url -> retry count
    # Single-shot fields (kind == SINGLE_SHOT): root_url holds the first URL (or
    # "" for batch); results holds the response model's own dump per entry.
    results: list[dict[str, JsonValue]] = field(default_factory=list)
    # Runner live-delta mode: reload_state carries the persisted visited count and
    # only unpersisted results/visited additions; a successful save clears them.
    collections_delta: bool = False
    visited_total: int = 0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    error: str | None = None
    stats: dict[str, int] = field(default_factory=_default_stats)
    policy_manifest: PolicyManifest | None = None
    host_policy: HostPolicy = field(default_factory=HostPolicy.unrestricted, repr=False, compare=False)
    # Deployment tier held on the row: a job outlives its request, and a stored
    # policy that omitted a limit must resolve as the operator's, not the default.
    tier: PolicyTier = field(default_factory=PolicyTier.model_defaults, repr=False, compare=False)

    def __setattr__(self, name: str, value: object) -> None:
        """The one frontier door: a rebind is a content mutation, never a version reset."""
        if name == "frontier" and isinstance(value, list):
            current = self.__dict__.get("frontier")
            if isinstance(current, FrontierQueue):
                current.assign(value)
                return
            value = FrontierQueue(value)
        super().__setattr__(name, value)

    def visited_count(self) -> int:
        """Pages visited so far: persisted count plus unsaved delta additions."""
        if self.collections_delta:
            return self.visited_total + len(self.visited)
        return len(self.visited)

    def frontier_extra(self) -> int:
        """Rows the ``frontier`` list does not carry: non-zero only for a head window.

        A ceiling that bounds discovery on ``len(frontier)`` reads the window and
        retires the cap; that gate adds this instead. Whole reads report zero.
        """
        return 0 if not self.frontier_windowed else max(0, self.frontier_offset)

    def discard_logged_frontier(self, entries: Iterable[FrontierEntry], *, mark: int) -> None:
        """The runner's logged discard: removals, mark and the order-free delete as one.

        The persist deletes every logged url and trusts the surviving prefix only
        while ``order`` holds; ``mark`` is what the live prefix still covers.
        """
        removed = list(entries)
        if isinstance(self.frontier, FrontierQueue):
            self.frontier.discard_logged(removed, removed=removed)
        else:
            for entry in removed:
                self.frontier.remove(entry)
        self.frontier_removed.extend(entry.url for entry in removed)
        self.frontier_mark = mark

    @classmethod
    def from_json(cls, data: CrawlJobRow, *, host_policy: HostPolicy, tier: PolicyTier) -> CrawlJobState:
        """Build one live record from the declared row record."""
        status = data.get("status", JobStatus.PENDING.value)
        kind = data.get("kind", JobKind.WHOLE_SITE.value)
        policy = read_policy(data["policy"], tier)
        root_url = str(data.get("root_url") or "")
        admitted_root = admit_or_none(root_url, policy=host_policy)
        root_url = admitted_root.raw if admitted_root is not None else ""
        frontier, deduped = normalize_frontier(
            data.get("frontier", []), root_url=root_url, policy=policy, host_policy=host_policy
        )
        in_flight, _in_flight_dropped = normalize_frontier(
            data.get("in_flight", []), root_url=root_url, policy=policy, host_policy=host_policy
        )
        claimed_by, claimed_at = _read_claim_fields(data)
        job = cls(
            job_id=str(data.get("job_id") or ""),
            kind=JobKind(kind),
            root_url=root_url,
            owner=str(data.get("owner") or ""),
            policy=policy,
            status=JobStatus(status),
            claimed_by=claimed_by,
            claimed_at=claimed_at,
            generation=_guarded_int(data.get("generation", 0), field_name="generation", default=0),
            frontier=frontier,
            visited=normalize_visited(list(data.get("visited", [])), host_policy=host_policy),
            in_flight=in_flight,
            transient_retries=read_transient_retries(
                dict(data.get("transient_retries", {})), host_policy=host_policy
            ),
            results=list(data.get("results", [])),
            created_at=_finite_float(data.get("created_at", 0.0), field_name="created_at", default=0.0),
            updated_at=_finite_float(data.get("updated_at", 0.0), field_name="updated_at", default=0.0),
            error=data.get("error") if isinstance(data.get("error"), str) else None,
            stats=_normalized_stats(data.get("stats", {})),
            policy_manifest=_read_policy_manifest(data.get("policy_manifest")),
            host_policy=host_policy,
            tier=tier,
        )
        job.visited_mark = len(job.visited)
        job.visited_total = len(job.visited)
        job.frontier_mark = len(job.frontier)
        job.frontier_removed.extend(NormalizedUrl(raw, policy=host_policy) for raw in deduped)
        return job


#: Late-write fence: a tombstoned row or a stale generation makes the upsert a
#: no-op, so an orphaned thread cannot overwrite a terminal row's reason.
_UPSERT_JOB_ROW_SQL = """
      INSERT INTO crawl_jobs (
          job_id, kind, root_url, policy, status, created_at, updated_at,
          error, stats, in_flight, transient_retries, owner, claimed_by, claimed_at,
          generation, policy_manifest
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(job_id) DO UPDATE SET
    kind=excluded.kind,
    root_url=excluded.root_url,
    policy=excluded.policy,
    updated_at=excluded.updated_at,
    error=excluded.error,
    stats=excluded.stats,
    in_flight=excluded.in_flight,
    transient_retries=excluded.transient_retries,
    generation=excluded.generation,
    policy_manifest=excluded.policy_manifest
WHERE deleted_at IS NULL AND crawl_jobs.generation + 1 = excluded.generation
"""


def _json(value) -> str:
    return dump_json(value, separators=(",", ":"))


def _retries_payload(retries: dict[NormalizedUrl, int]) -> dict[str, int]:
    """Wire keys for the retry counter: the persisted column is text-keyed."""
    return {url.raw: attempts for url, attempts in retries.items()}


def _job_row_params(job: CrawlJobState) -> tuple[object, ...]:
    """The live-state columns of the job row, in ``_UPSERT_JOB_ROW_SQL`` order.
    Separate from the statement so the two cannot drift: a column added to the
    SQL without a matching entry here is a TypeError at first persist, not a silent drop.
    """
    return (
        job.job_id,
        job.kind.value,
        job.root_url,
        _json(_stored_policy(job.policy, job.tier)),
        job.status.value,
        job.created_at,
        job.updated_at,
        job.error,
        _json(job.stats),
        _json([_entry_payload(entry) for entry in job.in_flight]),
        _json(_retries_payload(job.transient_retries)),
        job.owner,
        job.claimed_by,
        job.claimed_at,
        job.generation + 1,
        _json(job.policy_manifest.model_dump(mode="json")) if job.policy_manifest is not None else None,
    )


def _create_job(
    store: JobStore,
    job_id: str,
    kind: JobKind,
    root_url: str,
    policy: CrawlPolicy,
    frontier: list[FrontierEntry] | None = None,
    *,
    owner: str = "",
    admission: RowAdmission | None = None,
) -> CrawlJobState:
    """The one place a job is born, for both kinds, and the one place it is written.
    A module function so the row's content and the locked write are one decision;
    the two kinds used to split across that boundary and drift (one lost its tier).
    """
    job = CrawlJobState(
        job_id=job_id,
        kind=kind,
        root_url=root_url,
        owner=owner,
        policy=policy,
        status=JobStatus.PENDING,
        frontier=frontier or [],
        host_policy=store._host_policy,
        tier=store.tier,
    )
    with store._lock:
        if not store._persist(job, admission=admission):
            with txn_read(store._conn, owner="job_store.create_refusal"):
                row = store._conn.execute(
                    "SELECT deleted_at FROM crawl_jobs WHERE job_id = ?", (job.job_id,)
                ).fetchone()
            tombstoned = row is not None and row["deleted_at"] is not None
            refusal = RowWriteRefused(
                f"job row {job.job_id!r} is tombstoned; a deleted job cannot be recreated"
                if tombstoned
                else f"job row {job.job_id!r} was changed by a concurrent writer; generation fence refused"
            )
            refusal.tombstoned = tombstoned
            raise refusal
    return job


__all__ = [
    "CrawlJobState",
]
