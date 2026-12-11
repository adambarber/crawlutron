"""A corrupt stored value never deletes a live row and never hides the one beside it.

The in-flight repair is its own column's rewrite, the stored-JSON door is total over
every refusal a document raises, and a bool is never a persisted integer.
"""

from __future__ import annotations

import logging
from typing import cast

import pytest

from crawlutron.storage.job_store import CrawlJobState, JobKind, JobStatus
from crawlutron.storage.job_store_read import normalize_job_state
from crawlutron.storage.job_store_state import CrawlJobRow
from crawlutron_extract.json_door import MAX_JSON_DEPTH
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, deployment_tier
from tests.storage._numeric_corruption import (
    _CHILD,
    _DEFAULT_STATS,
    _ROOT,
    _record,
    _store_and_job,
    _update_row,
    _warnings,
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
    def test_a_document_past_the_door_depth_bound_is_refused_before_parsing(self, store_and_job, caplog):
        """The declared bound is the refusal, not whichever stack the parser happens to have."""
        store, job = store_and_job
        _write_stats(store, job.job_id, "[" * (MAX_JSON_DEPTH + 1) + "]" * (MAX_JSON_DEPTH + 1))

        with caplog.at_level(logging.WARNING):
            loaded = store.load(job.job_id)

        assert loaded is not None and loaded.stats == _DEFAULT_STATS
        assert _record(caplog, "job_store_column_corrupt").__dict__["reason"] == "excessive depth"

    def test_a_document_at_the_depth_bound_loads_quietly(self, store_and_job, caplog):
        """The bound is inclusive: exactly MAX_JSON_DEPTH containers is admitted."""
        store, job = store_and_job
        at_bound = '{"a":' * MAX_JSON_DEPTH + "1" + "}" * MAX_JSON_DEPTH
        _write_stats(store, job.job_id, at_bound)

        with caplog.at_level(logging.WARNING):
            loaded = store.load(job.job_id)

        assert loaded is not None
        assert _warnings(caplog) == []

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

    def test_a_blob_in_a_text_column_reads_as_its_default(self, store_and_job, caplog):
        """SQLite returns a BLOB as bytes whatever the column declares; the depth walk
        iterates ints, so the door's type guard is what keeps the load from crashing."""
        store, job = store_and_job
        _update_row(store, job.job_id, "stats", b"\xff")

        with caplog.at_level(logging.WARNING):
            loaded = store.load(job.job_id)

        assert loaded is not None and loaded.stats == _DEFAULT_STATS
        assert _record(caplog, "job_store_column_corrupt").__dict__["column"] == "stats"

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

    def test_a_mapping_generation_is_corrupt_not_an_int(self, caplog):
        """A non-numeric object crosses the int door as a TypeError, not a silent int."""
        row = cast(CrawlJobRow, {**_DECLARED_ROW, "generation": {"deep": 1}})

        with caplog.at_level(logging.WARNING):
            state = CrawlJobState.from_json(row, host_policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())

        assert state.generation == 0
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "generation"


class TestStampCoercion:
    """A stamp is a finite number or it is corrupt: a bool is not a date."""

    @pytest.mark.parametrize("value", [True, False], ids=["true", "false"])
    def test_a_bool_stamp_is_corrupt_not_a_timestamp(self, caplog, value):
        """bool passes isinstance(int) and float() turns it into 1.0/0.0 -- a fake instant."""
        row = cast(CrawlJobRow, {**_DECLARED_ROW, "created_at": value})

        with caplog.at_level(logging.WARNING):
            state = CrawlJobState.from_json(row, host_policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())

        assert state.created_at == 0.0
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "created_at"

    def test_a_null_stamp_reads_as_zero(self, caplog):
        """A missing stamp is no instant: the nan arm reads it as the default, logged."""
        row = cast(CrawlJobRow, {**_DECLARED_ROW, "created_at": None})

        with caplog.at_level(logging.WARNING):
            state = CrawlJobState.from_json(row, host_policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())

        assert state.created_at == 0.0
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "created_at"

    def test_an_overflowing_stamp_reads_as_zero(self, caplog):
        """float(10**400) raises OverflowError, which the uncoercible arm must catch."""
        row = cast(CrawlJobRow, {**_DECLARED_ROW, "created_at": 10**400})

        with caplog.at_level(logging.WARNING):
            state = CrawlJobState.from_json(row, host_policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())

        assert state.created_at == 0.0
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "created_at"

    def test_a_bool_claim_stamp_is_undated_and_quiet(self, caplog):
        """A bool is not a persisted number: the stamp door refuses it without a numeric warning."""
        row = cast(CrawlJobRow, {**_DECLARED_ROW, "claimed_at": True})

        with caplog.at_level(logging.WARNING):
            state = CrawlJobState.from_json(row, host_policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())

        assert state.claimed_at is None
        assert [r for r in caplog.records if r.getMessage() == "persisted_numeric_corrupt"] == []


class TestNonFiniteStatsValue:
    def test_a_non_finite_stat_built_past_the_store_logs_and_reads_default(self, caplog, monkeypatch):
        """The stats map is normalized at its second layer too, not only at the parse."""
        job = CrawlJobState(job_id="stats-layer", root_url=_ROOT, host_policy=UNRESTRICTED_HOST_POLICY)
        monkeypatch.setattr(job, "stats", {"total_crawled": float("inf")})

        with caplog.at_level(logging.WARNING):
            normalized = normalize_job_state(job)

        assert normalized.stats == _DEFAULT_STATS
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "stats.total_crawled"
