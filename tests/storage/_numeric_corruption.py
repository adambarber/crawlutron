"""Shared arrangements for the persisted-numeric corruption suites.

Both suites corrupt one stored column through raw SQL and read the storage layer's
warnings back; they live here so neither copy drifts from the other.
"""

from __future__ import annotations

import logging
import pathlib

from crawlutron.models.json_value import JsonValue
from tests._job_harnesses import make_job_store, raw_job_row

_ROOT = "https://example.test/root"
_CHILD = "https://example.test/child"
_OTHER = "https://example.test/other"
_DEPTH = 4
_HUGE = 10**400
_DEPTH_POLICY: dict[str, JsonValue] = {"limits": {"max_depth": _DEPTH}}
_DEFAULT_STATS = {
    "total_crawled": 0,
    "total_failed": 0,
    "cap_truncated": 0,
    "cap_frontier": 0,
    "cap_overcommitted": 0,
}


def _store_and_job(tmp_path: pathlib.Path):
    store = make_job_store(str(tmp_path))
    return store, store.create(_ROOT, _DEPTH_POLICY)


def _update_row(store, job_id: str, column: str, value: object) -> None:
    with raw_job_row(store) as connection:
        connection.execute(f"UPDATE crawl_jobs SET {column} = ? WHERE job_id = ?", (value, job_id))


def _warnings(caplog) -> list[str]:
    """The storage layer's warning events: ambient deployment warnings are not these tests' subject."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and record.name.startswith("crawlutron.storage")
    ]


def _record(caplog, event: str) -> logging.LogRecord:
    return next(record for record in caplog.records if record.getMessage() == event)
