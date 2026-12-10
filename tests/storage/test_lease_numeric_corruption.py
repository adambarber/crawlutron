"""The runner lease is a persisted numeric surface: an undatable stamp is stale, not forever.

A claim stamped at infinity reads fresh forever (the job is wedged) and a NaN stamp
reads stale by accident; both are refused by name and the ordinary stale path applies.
"""

from __future__ import annotations

import logging

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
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
