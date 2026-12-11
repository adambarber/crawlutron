"""The runner lease is a persisted numeric surface: an undatable stamp is stale, not forever.

A claim stamped at infinity reads fresh forever (the job is wedged) and a NaN stamp
reads stale by accident; both are refused by name and the ordinary stale path applies.
"""

from __future__ import annotations

import logging

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.service.job_recovery import recover_orphaned_running_jobs
from crawlutron.storage.job_store import JobStatus
from tests.storage._numeric_corruption import (
    _ROOT,
    _record,
    _store_and_job,
    _update_row,
    _warnings,
)


class TestNonFiniteClaim:
    def _claimed_job(self, job_store):
        job = job_store.create(_ROOT, CrawlPolicy())
        assert job_store.set_status(
            job.job_id, JobStatus.RUNNING, expected=JobStatus.PENDING, claimed_by="token-1", claim_now=1000.0
        )
        _update_row(job_store, job.job_id, "claimed_at", float("inf"))
        return job

    def test_an_undatable_claim_reads_as_undated(self, job_store, caplog):
        job = self._claimed_job(job_store)

        with caplog.at_level(logging.WARNING):
            claimed_by, claimed_at, status = job_store.running_claim(job.job_id)

        assert (claimed_by, claimed_at, status) == ("token-1", None, JobStatus.RUNNING.value)
        assert _warnings(caplog) == ["persisted_numeric_corrupt"]

    def test_an_undatable_stamp_on_the_load_path_reads_as_undated(self, job_store, caplog):
        """The row read shares the lease's stamp door: a load is its other entry point."""
        job = self._claimed_job(job_store)

        with caplog.at_level(logging.WARNING):
            loaded = job_store.load(job.job_id)

        assert loaded is not None
        assert loaded.claimed_at is None
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "claimed_at"

    def test_a_missing_row_has_no_fresh_claim(self, job_store):
        assert job_store.is_job_claim_fresh("no-such-job", now=2000.0) is False

    def test_an_undatable_claim_is_not_fresh(self, job_store, caplog):
        job = self._claimed_job(job_store)

        with caplog.at_level(logging.WARNING):
            fresh = job_store.is_job_claim_fresh(job.job_id, now=2000.0, claim_seconds=10.0)

        assert fresh is False
        assert _warnings(caplog) == ["persisted_numeric_corrupt"]

    @pytest.mark.parametrize("column", ["created_at", "updated_at"], ids=["created", "updated"])
    @pytest.mark.parametrize(
        "value", [float("inf"), float("-inf"), "not-a-time"], ids=["inf", "-inf", "text"]
    )
    def test_a_non_finite_timestamp_reads_as_zero(self, tmp_path, caplog, column, value):
        store, job = _store_and_job(tmp_path)
        _update_row(store, job.job_id, column, value)

        with caplog.at_level(logging.WARNING):
            loaded = store.load(job.job_id)

        assert loaded is not None
        assert getattr(loaded, column) == 0.0
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == column


class TestUndatableClaimIsStale:
    """An undatable stamp is stale everywhere the lease decides: the wedge is the bug.

    ``running_claim`` refuses it in Python; every SQL predicate compares the raw
    column, so the same stamp must read as unset there too -- one stamp, one verdict.
    """

    def _claimed(self, job_store, raw):
        job = job_store.create(_ROOT, CrawlPolicy())
        assert job_store.set_status(
            job.job_id,
            JobStatus.RUNNING,
            expected=JobStatus.PENDING,
            claimed_by="token-1",
            claim_now=1000.0,
        )
        _update_row(job_store, job.job_id, "claimed_at", raw)
        return job

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (float("inf"), (False, True, True)),
            (float("-inf"), (False, True, True)),
            (float("nan"), (False, True, True)),
            (1e400, (False, True, True)),
            ("not-a-time", (False, True, True)),
            (-0.0, (False, True, True)),
            (1e308, (True, False, False)),
        ],
        ids=["inf", "-inf", "nan", "overflow", "text", "negative-zero", "huge-finite"],
    )
    def test_every_lease_predicate_reads_one_stamp_the_same_way(self, job_store, caplog, raw, expected):
        fresh, claimable, retirable = expected
        first = self._claimed(job_store, raw)
        second = self._claimed(job_store, raw)

        with caplog.at_level(logging.WARNING):
            assert job_store.is_job_claim_fresh(first.job_id, now=2000.0, claim_seconds=10.0) is fresh
            assert (
                job_store.claim_running(first.job_id, "token-2", now=2000.0, claim_seconds=10.0) is claimable
            )
            assert (
                job_store.retire_orphan_running(
                    second.job_id, JobStatus.PENDING, now=2000.0, claim_seconds=10.0
                )
                is retirable
            )

    async def test_boot_recovery_retires_an_undatable_claim(self, job_store):
        job = self._claimed(job_store, float("inf"))

        recovered = await recover_orphaned_running_jobs(job_store, now=2000.0, claim_seconds=10.0)

        assert recovered == 1
        row = await job_store.aload(job.job_id)
        assert row is not None and row.status is JobStatus.PENDING and row.claimed_by is None

    def test_a_running_takeover_reads_an_undatable_stamp_as_unset(self, job_store):
        job = self._claimed(job_store, float("inf"))

        assert (
            job_store.set_status(
                job.job_id,
                JobStatus.RUNNING,
                expected=JobStatus.RUNNING,
                claimed_by="token-2",
                claim_now=2000.0,
            )
            is True
        )
