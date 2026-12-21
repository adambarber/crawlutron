"""The declared reads off the crawl-jobs row: the row record's walk into
``CrawlJobState``, the live-state merge, and the status projection.

Every read here consumes the declared ``CrawlJobRow`` shape.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import TypedDict

from crawlutron.admission.policy import PolicyTier, read_policy
from crawlutron.models.json_value import JsonValue
from crawlutron.models.policy_manifest import PolicyManifest
from crawlutron.safety.json_safe import DepthRefused, ParseRefused, parse_stored_json
from crawlutron.storage.safe_db import txn_read
from safe_url import HostPolicy
from safe_url.normalized_url import NormalizedUrl, admit_or_none
from safe_url.url_redaction import redact_urls_in_text

from .job_store_collections import (
    FrontierEntry,
    FrontierEntryDict,
    OrderedUrlSet,
    _finite_int,
    _PersistedNumericRefused,
)
from .job_store_state import (
    CrawlJobRow,
    CrawlJobState,
    _normalized_stats,
    _read_policy_manifest,
)

_logger = logging.getLogger(__name__)


def _refusal_reason(error: ParseRefused | ValueError) -> str:
    """Why a stored document was refused, named for the log's ``reason`` field."""
    if isinstance(error, DepthRefused):
        return "excessive depth"
    if isinstance(error, ParseRefused):
        return "non-finite number"
    if isinstance(error, json.JSONDecodeError):
        return "invalid JSON"
    return "unrepresentable number"


def _stored_json[Stored](text: str, *, column: str, default: Stored) -> Stored:
    """A stored JSON column: an unreadable document reads as ``default`` and is logged."""
    try:
        payload = parse_stored_json(text)
    except (ParseRefused, ValueError) as error:
        _logger.warning(
            "job_store_column_corrupt",
            extra={"column": column, "reason": _refusal_reason(error)},
        )
        return default
    if isinstance(payload, type(default)):
        return payload
    return default


def _stored_policy_manifest(text: str | None) -> dict[str, JsonValue] | None:
    """A stored manifest document: corrupt or non-object text reads as absent, logged."""
    if text is None:
        return None
    try:
        payload = parse_stored_json(text)
    except (ParseRefused, ValueError) as error:
        _logger.warning(
            "job_store_column_corrupt",
            extra={"column": "policy_manifest", "reason": _refusal_reason(error)},
        )
        return None
    if not isinstance(payload, dict):
        _logger.warning("persisted_policy_manifest_corrupt")
        return None
    return payload


def warn_job_load_corrupt(job_id: str, exc: ParseRefused | ValueError) -> None:
    """Log one row-load refusal with the identifier and error redacted."""
    _logger.warning(
        "job_store_load_corrupt",
        extra={"job_id": redact_urls_in_text(job_id), "error": redact_urls_in_text(str(exc))},
    )


def read_row_state_for_caller(
    conn: sqlite3.Connection,
    job_id: str,
    caller_id: str,
    *,
    host_policy: HostPolicy,
    tier: PolicyTier,
) -> CrawlJobState | None:
    """Owner-scoped row-only read: policy, stats and manifest without accumulator tables."""
    statement, params = owner_statement(
        "SELECT job_id, kind, owner, root_url, policy, status, created_at, updated_at, error, "
        "stats, in_flight, transient_retries, claimed_by, claimed_at, generation, policy_manifest "
        "FROM crawl_jobs",
        True,
        "",
        caller_id,
    )
    try:
        with txn_read(conn, owner="job_store.row_state_for_caller"):
            row = conn.execute(statement, (job_id, *params)).fetchone()
            if row is None:
                return None
            return row_to_state(row, visited=[], results=[], frontier=[], host_policy=host_policy, tier=tier)
    except (ParseRefused, ValueError) as exc:
        warn_job_load_corrupt(job_id, exc)
        return None


def row_to_state(
    row: sqlite3.Row,
    *,
    visited: list[str],
    results: list[dict[str, JsonValue]],
    frontier: list[FrontierEntryDict],
    host_policy: HostPolicy,
    tier: PolicyTier,
) -> CrawlJobState:
    """One row, read through the declared record: every ``json.loads`` column
    lands in ``CrawlJobRow`` under its declared type -- the read no longer
    guesses the shape it wrote."""
    job_id = row["job_id"]
    try:
        stored_policy = parse_stored_json(row["policy"])
    except ParseRefused as error:
        # Identity column CHOICE: a refused policy is no job, not a crash -- distinct
        # from admission.read_policy, which repairs a policy to a value (a marker raises).
        raise ValueError(f"stored policy refused: {error}") from error
    policy: dict[str, JsonValue] = stored_policy if isinstance(stored_policy, dict) else {}
    stats: dict[str, int] = _stored_json(row["stats"], column="stats", default={}) if row["stats"] else {}
    in_flight: list[FrontierEntryDict] = _stored_json(row["in_flight"], column="in_flight", default=[])
    transient_retries: dict[str, int] = _stored_json(
        row["transient_retries"], column="transient_retries", default={}
    )
    job = CrawlJobState.from_json(
        {
            "job_id": job_id,
            "kind": row["kind"],
            "owner": row["owner"],
            "root_url": row["root_url"],
            "policy": policy,
            "status": row["status"],
            "frontier": frontier,
            "visited": visited,
            "results": results,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "error": row["error"],
            "stats": stats,
            "in_flight": in_flight,
            "transient_retries": transient_retries,
            "claimed_by": row["claimed_by"] if "claimed_by" in row.keys() else None,
            "claimed_at": row["claimed_at"] if "claimed_at" in row.keys() else None,
            "generation": row["generation"] if "generation" in row.keys() else 0,
            "policy_manifest": _stored_policy_manifest(row["policy_manifest"])
            if "policy_manifest" in row.keys()
            else None,
        },
        host_policy=host_policy,
        tier=tier,
    )
    # The read establishes identity; re-derive it over the assembled collections
    # once per load, so no writer can leave a row reading as two.
    return normalize_job_state(job)


def normalize_job_state(job: CrawlJobState) -> CrawlJobState:
    """Re-derive one live job's identity over its collections.

    The collections are records the process built, so this is a merge, not a
    shape coercion -- the two no longer share a shape-forgiving path."""
    admitted_root = admit_or_none(job.root_url, policy=job.host_policy)
    root_url = admitted_root.raw if admitted_root is not None else ""
    policy = read_policy(job.policy, job.tier)
    visited, frontier, in_flight, dropped = _merge_live_collections(
        root_url=root_url,
        host_policy=job.host_policy,
        visited=job.visited,
        frontier=job.frontier,
        in_flight=job.in_flight,
    )
    transient_retries: dict[NormalizedUrl, int] = {}
    for url, attempts in job.transient_retries.items():
        try:
            value = _finite_int(attempts)
        except _PersistedNumericRefused:
            _logger.warning(
                "persisted_numeric_corrupt",
                extra={"field": "transient_retries", "url": redact_urls_in_text(url.raw)},
            )
            continue
        except (TypeError, ValueError):
            continue
        transient_retries[url] = max(transient_retries.get(url, 0), value)
    job.root_url = root_url
    job.policy = policy
    job.visited = visited
    # The merge drops entries visited or in_flight already covers: those
    # drops are the queue's deletions, logged so the next persist deletes them.
    job.frontier_removed.extend(entry.url for entry in dropped)
    job.frontier_mark = len(frontier)
    job.frontier = frontier
    job.in_flight = in_flight
    job.transient_retries = transient_retries
    job.stats = _normalized_stats(job.stats)
    return job


def _merge_live_collections(
    *,
    root_url: str,
    host_policy: HostPolicy,
    visited: OrderedUrlSet,
    frontier: list[FrontierEntry],
    in_flight: list[FrontierEntry],
) -> tuple[OrderedUrlSet, list[FrontierEntry], list[FrontierEntry], list[FrontierEntry]]:
    """The live merge the row read's normalization once duplicated: the root folds
    to depth 0, visited wins, in_flight folds to the frontier's shallowest depth.
    Returns the dropped frontier entries too, so the caller can log deletions."""
    canonical_root = admit_or_none(root_url, policy=host_policy)
    folded_frontier = [
        entry
        if not (canonical_root is not None and entry.url == canonical_root)
        else FrontierEntry(url=entry.url, depth=0, priority=entry.priority)
        for entry in frontier
    ]
    frontier_by_url = {entry.url: entry for entry in folded_frontier}
    folded_in_flight = [
        FrontierEntry(
            url=entry.url,
            depth=min(entry.depth, frontier_by_url[entry.url].depth)
            if entry.url in frontier_by_url
            else entry.depth,
            priority=entry.priority,
        )
        for entry in in_flight
        if entry.url not in visited
    ]
    in_flight_ids = {entry.url for entry in folded_in_flight}
    kept_frontier = []
    dropped_frontier = []
    for entry in folded_frontier:
        if entry.url not in visited and entry.url not in in_flight_ids:
            kept_frontier.append(entry)
        else:
            dropped_frontier.append(entry)
    return visited, kept_frontier, folded_in_flight, dropped_frontier


# Every field the job response exposes, shared by single and list reads so the
# two cannot drift; counts are index probes in the statement, not per-row reads.
JOB_STATUS_PROJECTION = """
    SELECT job_id, root_url, status, created_at, updated_at, stats, error, owner,
           policy_manifest,
           COALESCE(kind, 'whole_site') AS kind,
           (SELECT count(*) FROM crawl_job_frontier f WHERE f.job_id = crawl_jobs.job_id) AS frontier_size,
           (SELECT count(*) FROM crawl_job_visited v WHERE v.job_id = crawl_jobs.job_id) AS visited_size,
           (SELECT count(*) FROM crawl_job_results r WHERE r.job_id = crawl_jobs.job_id) AS results_count,
           COALESCE(json_extract(stats, '$.cap_truncated'), 0) AS cap_truncated
      FROM crawl_jobs
"""

# The list order: newest first, with the job id breaking a tie, so a page of
# two rows created in the same instant has one order and not two.
JOB_LIST_ORDER = " ORDER BY created_at DESC, job_id DESC"


def owner_statement(
    projection: str, where_job_id: bool, tail: str, owner: str | None
) -> tuple[str, tuple[object, ...]]:
    """The owner-filtered read statement and its bindings, every fragment a
    module literal (empty string is a real owner, so the split is on None alone)."""
    anchor = " WHERE job_id = ?" if where_job_id else " WHERE 1=1"
    owner_clause = "" if owner is None else " AND owner = ?"
    statement = projection + anchor + owner_clause + " AND deleted_at IS NULL" + tail
    return statement, () if owner is None else (owner,)


class JobStatusView(TypedDict):
    """The status view: one record, one declared shape, every key mandatory.
    A TypedDict so the compiler catches a view/response-model key mismatch (the
    old dict[str, Any] dropped kind silently, which recovery read as whole-site).
    """

    job_id: str
    root_url: str
    owner: str
    status: str
    kind: str
    created_at: float
    updated_at: float
    frontier_size: int
    visited_size: int
    results_count: int
    cap_truncated: bool
    stats: dict[str, int]
    error: str | None
    policy_manifest: PolicyManifest | None


def status_row(row: sqlite3.Row) -> JobStatusView:
    """Shape one projected row into the status view the API returns.

    Counts are projection columns, so a list row and a single read cannot disagree.
    """
    return {
        "job_id": row["job_id"],
        "root_url": row["root_url"],
        "owner": row["owner"],
        "status": row["status"],
        "kind": row["kind"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "frontier_size": row["frontier_size"] or 0,
        "visited_size": row["visited_size"],
        "results_count": row["results_count"],
        "cap_truncated": bool(row["cap_truncated"]),
        # The stats column was written from ``dict[str, int]``; the read is the
        # checked one, so a corrupt column reads as zeros, never as the raw value.
        "stats": _normalized_stats(_stored_json(row["stats"], column="stats", default={}))
        if row["stats"]
        else {},
        "error": row["error"],
        "policy_manifest": _read_policy_manifest(_stored_policy_manifest(row["policy_manifest"])),
    }


__all__ = [
    "CrawlJobRow",
    "JOB_LIST_ORDER",
    "JOB_STATUS_PROJECTION",
    "JobStatusView",
    "normalize_job_state",
    "owner_statement",
    "read_row_state_for_caller",
    "row_to_state",
    "status_row",
    "warn_job_load_corrupt",
]
