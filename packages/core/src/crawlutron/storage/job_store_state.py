"""The crawl-job record and the row's write spelling.

``_job_row_params`` is the only place the record flattens to the store's JSON
spelling; the read side (``job_store_read``) consumes that declared shape.
"""

from __future__ import annotations

import json
import logging
import math
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypedDict

from crawlutron.admission.policy import PolicyTier, read_policy
from crawlutron.admission.policy import stored_policy as _stored_policy
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.safety.json_safe import dump_json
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
    normalize_frontier,
    normalize_visited,
    read_transient_retries,
)

if TYPE_CHECKING:
    from crawlutron.models.json_value import JsonValue

    from .job_store import JobStore

_logger = logging.getLogger(__name__)

_STATS_KEYS = ("total_crawled", "total_failed", "cap_truncated", "cap_frontier", "cap_overcommitted")


def _default_stats() -> dict[str, int]:
    return {key: 0 for key in _STATS_KEYS}


class _PersistedNumericRefused(ValueError):
    """A persisted number no int represents: infinity or NaN, not a bad spelling."""


def _is_finite_number(value: float | str) -> bool:
    """Whether ``value``'s numeric reading is finite; a non-number spelling is int()'s to report."""
    try:
        return math.isfinite(float(value))
    except ValueError:
        return True


def _finite_int(value: object) -> int:
    """A persisted number as a non-negative int; a non-finite one is a named refusal."""
    if not isinstance(value, int | float | str):
        raise TypeError(f"not a persisted number: {type(value).__name__}")
    if isinstance(value, float | str) and not _is_finite_number(value):
        raise _PersistedNumericRefused(f"persisted number must be finite, got {value!r}")
    return max(0, int(value))


def _finite_float(value: object, *, field_name: str, default: float) -> float:
    """A persisted timestamp: a non-finite or uncoercible one reads as ``default``, logged."""
    try:
        number = float(value) if isinstance(value, int | float | str) else math.nan
    except (ValueError, OverflowError):
        number = math.nan
    if not math.isfinite(number):
        _logger.warning("persisted_numeric_corrupt", extra={"field": field_name})
        return default
    return number


def _guarded_int(value: object, *, field_name: str, default: int) -> int:
    """A persisted integer: a bool, non-finite or uncoercible one reads as ``default``, logged."""
    try:
        if isinstance(value, bool):
            raise TypeError(f"a bool is not a persisted integer: {value!r}")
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


def _read_claim_fields(data: CrawlJobRow) -> tuple[str | None, float | None]:
    claimed_by = data.get("claimed_by")
    claimed_at = data.get("claimed_at")
    owner = str(claimed_by) if isinstance(claimed_by, str) and claimed_by else None
    at = (
        float(claimed_at)
        if isinstance(claimed_at, (int, float)) and not isinstance(claimed_at, bool)
        else None
    )
    if at is not None and not math.isfinite(at):
        _logger.warning("persisted_numeric_corrupt", extra={"field": "claimed_at"})
        at = None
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
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    error: str | None = None
    stats: dict[str, int] = field(default_factory=_default_stats)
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
            host_policy=host_policy,
            tier=tier,
        )
        job.visited_mark = len(job.visited)
        job.frontier_mark = len(job.frontier)
        job.frontier_removed.extend(NormalizedUrl(raw, policy=host_policy) for raw in deduped)
        return job


#: Late-write fence: a tombstoned row or a stale generation makes the upsert a
#: no-op, so an orphaned thread cannot overwrite a terminal row's reason.
_UPSERT_JOB_ROW_SQL = """
      INSERT INTO crawl_jobs (
          job_id, kind, root_url, policy, status, created_at, updated_at,
          error, stats, in_flight, transient_retries, owner, claimed_by, claimed_at,
          generation
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(job_id) DO UPDATE SET
    kind=excluded.kind,
    root_url=excluded.root_url,
    policy=excluded.policy,
    updated_at=excluded.updated_at,
    error=excluded.error,
    stats=excluded.stats,
    in_flight=excluded.in_flight,
    transient_retries=excluded.transient_retries,
    generation=excluded.generation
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
        _json(_stored_policy(job.policy)),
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
        store._persist(job)
    return job


__all__ = [
    "CrawlJobState",
]


_CAS_STATUS_SQL = """
      -- json_each keeps the expected set a BOUND parameter; COALESCE keeps the
      -- stored error on an error-less CAS (the stamp rides the CAS).
      UPDATE crawl_jobs SET status = ?, updated_at = ?,
                             error = COALESCE(?, error)
      WHERE job_id = ? AND deleted_at IS NULL
        AND status IN (SELECT value FROM json_each(?))
"""
