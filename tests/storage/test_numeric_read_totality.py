"""A corrupt stored value never deletes a live row and never hides the one beside it.

The in-flight repair is its own column's rewrite, the stored-JSON door is total over
every refusal a document raises, and a bool is never a persisted integer.
"""

from __future__ import annotations

import logging

import pytest

from crawlutron.storage.job_store import CrawlJobState, JobKind, JobStatus
from crawlutron.storage.job_store_read import normalize_job_state
from crawlutron.storage.job_store_state import CrawlJobRow
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, deployment_tier
from tests.storage._numeric_corruption import (
    _CHILD,
    _DEFAULT_STATS,
    _ROOT,
    _record,
    _store_and_job,
    _update_row,
)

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
}


@pytest.fixture
def store_and_job(tmp_path):
    """A store closed at teardown: a failing test must not leak its connection."""
    store, job = _store_and_job(tmp_path)
    yield store, job
    store.close()


def _write_stats(store, job_id: str, text: str) -> None:
    _update_row(store, job_id, "stats", text)


class TestCorruptInFlight:
    def test_an_in_flight_repair_is_not_a_frontier_table_deletion(self):
        """The in-flight column is rewritten wholesale; its drops delete no frontier row."""
        row: CrawlJobRow = {
            **_DECLARED_ROW,
            "frontier": [{"url": _CHILD, "depth": 1}],
            "in_flight": [{"url": _CHILD, "depth": 2}, {"url": _CHILD, "depth": 5}],
        }

        state = CrawlJobState.from_json(row, host_policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())

        assert [(entry.url.raw, entry.depth) for entry in state.in_flight] == [(_CHILD, 2)]
        assert state.frontier_removed == [], "a dropped in-flight duplicate is not a table deletion"


class TestStoredJsonDoor:
    def test_a_document_nested_past_the_parser_stack_reads_as_corruption(self, store_and_job, caplog):
        store, job = store_and_job
        _write_stats(store, job.job_id, "[" * 100_000 + "]" * 100_000)

        with caplog.at_level(logging.WARNING):
            loaded = store.load(job.job_id)

        assert loaded is not None and loaded.stats == _DEFAULT_STATS
        assert _record(caplog, "job_store_column_corrupt").__dict__["reason"] == "excessive depth"

    def test_an_oversized_int_literal_loads_the_row_with_its_status(self, store_and_job, caplog):
        """A 4301-digit int is a parse ValueError, not row corruption: the row survives."""
        store, job = store_and_job
        _write_stats(store, job.job_id, '{"total_crawled": ' + "9" * 4301 + "}")

        with caplog.at_level(logging.WARNING):
            loaded = store.load(job.job_id)
            status = store.status_row(job.job_id)

        assert loaded is not None and loaded.status is JobStatus.PENDING
        assert loaded.stats == _DEFAULT_STATS
        assert status is not None and status["stats"] == _DEFAULT_STATS
        reasons = {
            record.__dict__["reason"]
            for record in caplog.records
            if record.getMessage() == "job_store_column_corrupt"
        }
        assert reasons == {"unrepresentable number"}

    def test_invalid_json_in_a_column_reads_as_its_default(self, store_and_job, caplog):
        store, job = store_and_job
        _write_stats(store, job.job_id, "{not json")

        with caplog.at_level(logging.WARNING):
            loaded = store.load(job.job_id)

        assert loaded is not None and loaded.stats == _DEFAULT_STATS
        assert _record(caplog, "job_store_column_corrupt").__dict__["reason"] == "invalid JSON"


class TestGenerationType:
    def test_a_bool_generation_is_corrupt_not_one(self, caplog):
        row: CrawlJobRow = {**_DECLARED_ROW, "generation": True}

        with caplog.at_level(logging.WARNING):
            state = CrawlJobState.from_json(row, host_policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())

        assert state.generation == 0
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "generation"

    def test_a_real_generation_is_admitted(self):
        row: CrawlJobRow = {**_DECLARED_ROW, "generation": 7}

        state = CrawlJobState.from_json(row, host_policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())

        assert state.generation == 7


class TestNonFiniteStatsValue:
    def test_a_non_finite_stat_built_past_the_store_logs_and_reads_default(self, caplog, monkeypatch):
        """The stats map is normalized at its second layer too, not only at the parse."""
        job = CrawlJobState(job_id="stats-layer", root_url=_ROOT, host_policy=UNRESTRICTED_HOST_POLICY)
        monkeypatch.setattr(job, "stats", {"total_crawled": float("inf")})

        with caplog.at_level(logging.WARNING):
            normalized = normalize_job_state(job)

        assert normalized.stats == _DEFAULT_STATS
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "stats.total_crawled"
