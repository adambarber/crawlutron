"""Shared arrangements for the persisted-numeric corruption suites.

Both suites corrupt one stored column through raw SQL and read the storage layer's
warnings back; they live here so neither copy drifts from the other.
"""

from __future__ import annotations

import logging
import pathlib
from typing import cast

from crawlutron.models.json_value import JsonValue
from crawlutron.storage.job_store import CrawlJobState, JobKind, JobStatus
from crawlutron.storage.job_store_state import CrawlJobRow
from tests._job_harnesses import loaded_job, make_job_store, raw_job_row
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, deployment_tier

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

#: One complete declared row, so a test varies exactly the field it is about.
_DECLARED_ROW: CrawlJobRow = {
    "job_id": "declared-row",
    "kind": JobKind.WHOLE_SITE.value,
    "owner": "",
    "root_url": _ROOT,
    "policy": {},
    "status": JobStatus.PENDING.value,
    "frontier": [],
    "visited": [],
    "results": [],
    "created_at": 0.0,
    "updated_at": 0.0,
    "error": None,
    "stats": {},
    "in_flight": [],
    "transient_retries": {},
    "claimed_by": None,
    "claimed_at": None,
    "generation": 0,
    "policy_manifest": None,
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


def _load_corrupt(store, job_id: str, caplog, column: str, text: object) -> tuple[CrawlJobState, list[str]]:
    """Corrupt one column, then read it back under capture: the value and the warnings."""
    _update_row(store, job_id, column, text)
    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job_id)
    return loaded, _warnings(caplog)


def _store_load_corrupt(
    store, job_id: str, caplog, column: str, text: object
) -> tuple[CrawlJobState | None, list[str]]:
    """The same arrangement through the store's own door, which can answer ``None``."""
    _update_row(store, job_id, column, text)
    with caplog.at_level(logging.WARNING):
        loaded = store.load(job_id)
    return loaded, _warnings(caplog)


def _read_row(caplog, field: str, value: object) -> CrawlJobState:
    """One declared row with exactly ``field`` overridden, read through the state door.

    The name is checked against the declared row's own keys, so a misspelled override is a
    loud failure instead of a row that silently asserts nothing about the field it names.
    """
    if field not in _DECLARED_ROW:
        raise AssertionError(f"{field!r} is not a declared row field: {sorted(_DECLARED_ROW)}")
    row = cast(CrawlJobRow, {**_DECLARED_ROW, field: value})
    with caplog.at_level(logging.WARNING):
        return CrawlJobState.from_json(row, host_policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())


def _unread(caplog, event: str = "persisted_numeric_corrupt") -> list[logging.LogRecord]:
    """Every captured event named ``event``: quiet rows assert this is empty."""
    return [record for record in caplog.records if record.getMessage() == event]
