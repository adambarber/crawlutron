"""One bounded-parameter job listing: LIMIT binds at the scan, counts never run."""

from __future__ import annotations

import sqlite3

from crawlutron.storage.safe_db import txn_read

from .job_store_read import (
    JOB_LIST_ORDER,
    JOB_STATUS_PROJECTION,
    owner_statement,
    status_row,
)


def read_job_list(
    conn: sqlite3.Connection,
    owner: str | None,
    *,
    limit: int | None = None,
    offset: int = 0,
) -> list:
    """One page of job status views from a single statement.

    Bind count is at most three (owner, limit, offset) at any table width;
    reentrant, joining the caller's transaction when one is open.
    """
    statement, params = owner_statement(JOB_STATUS_PROJECTION, False, JOB_LIST_ORDER, owner)
    if limit is not None:
        statement += " LIMIT ? OFFSET ?"
        params = (*params, max(0, limit), max(0, offset))
    with txn_read(conn, owner="job_store.read_job_list"):
        rows = conn.execute(statement, params).fetchall()
    return [status_row(r, 0, 0) for r in rows]
