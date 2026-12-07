"""Resume is a claim site: it must never leave a RUNNING row with no runner."""

from __future__ import annotations

import asyncio

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.json_value import JsonValue
from crawlutron.service import job_runner
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.safe_db import allow_on_loop
from tests._job_drivers import _seed_job
from tests._job_harnesses import make_job_store

ROOT = "http://example.test/root"
POLICY: dict[str, JsonValue] = {"limits": {"max_depth": 0, "max_pages": 0, "respect_robots": False}}


def _paused_row(store):
    job = _seed_job(store, ROOT, POLICY, frontier=[ROOT])
    with allow_on_loop():
        assert store.set_status(job.job_id, JobStatus.PAUSED, expected=JobStatus.PENDING)
    return job


class TestResumeOwnsTheShutdownInvariant:
    async def test_resume_before_shutdown_never_claims(self, tmp_path):
        """Kills the mutant that CASes PAUSED->RUNNING after shutdown was set."""
        store = make_job_store(tmp_path)
        job = _paused_row(store)
        shutdown = asyncio.Event()
        shutdown.set()
        try:
            outcome = await job_runner.resume_job(
                job.job_id, store, CrawlerSettings.from_mapping({}), shutdown
            )
            assert outcome == "conflict", f"resume reported {outcome!r} after shutdown was set"
            row = await store.aload(job.job_id)
            assert row is not None and row.status is JobStatus.PAUSED and row.claimed_by is None
        finally:
            store.close()

    async def test_a_shutdown_inside_resume_hands_the_claim_back(self, tmp_path, monkeypatch):
        """Kills the mutant that returns ok when shutdown lands after the claim CAS."""
        store = make_job_store(tmp_path)
        job = _paused_row(store)
        shutdown = asyncio.Event()
        real_status = store.aset_status

        async def claim_then_shutdown(*args, **kwargs):
            claimed = await real_status(*args, **kwargs)
            shutdown.set()
            return claimed

        monkeypatch.setattr(store, "aset_status", claim_then_shutdown)
        try:
            outcome = await job_runner.resume_job(
                job.job_id, store, CrawlerSettings.from_mapping({}), shutdown
            )
            assert outcome == "conflict", f"resume reported {outcome!r} after shutting down mid-CAS"
            row = await store.aload(job.job_id)
            assert row is not None and row.status is JobStatus.PAUSED and row.claimed_by is None
        finally:
            store.close()
