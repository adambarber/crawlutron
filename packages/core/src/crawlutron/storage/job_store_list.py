"""One bounded-parameter job listing: LIMIT binds at the scan, counts ride the projection."""

from __future__ import annotations

import sqlite3

from crawlutron.storage.safe_db import txn_read

from .job_store_read import (
    JOB_LIST_ORDER,
    JOB_STATUS_PROJECTION,
    owner_statement,
    status_row,
)

# The list carries no manifest payload: full manifests bloat the reply and the
# single-job endpoint already serves them.
_LIST_PROJECTION = JOB_STATUS_PROJECTION.replace("policy_manifest,", "NULL AS policy_manifest,", 1)


def status_filter(statuses: tuple[str, ...]) -> str:
    """The status predicate as a ``WHERE``-continuation, empty when unfiltered.

    One placeholder per caller-supplied status, rendered from that tuple, never
    hand-counted: a fourth status binds four values instead of three.
    """
    if not statuses:
        return ""
    placeholders = ", ".join("?" for _ in statuses)
    return f" AND status IN ({placeholders})"


def read_job_list(
    conn: sqlite3.Connection,
    owner: str | None,
    statuses: tuple[str, ...] = (),
    *,
    limit: int | None = None,
    offset: int = 0,
) -> list:
    """One page of job status views from a single statement.

    Bind count is at most five (owner, statuses, limit, offset) at any table
    width; reentrant, joining the caller's transaction when one is open.
    """
    tail = status_filter(statuses) + JOB_LIST_ORDER
    statement, params = owner_statement(_LIST_PROJECTION, False, tail, owner)
    params = (*params, *statuses)
    if limit is not None:
        statement += " LIMIT ? OFFSET ?"
        params = (*params, max(0, limit), max(0, offset))
    with txn_read(conn, owner="job_store.read_job_list"):
        rows = conn.execute(statement, params).fetchall()
    return [status_row(r) for r in rows]
