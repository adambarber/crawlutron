"""Resume is a claim site: it must never leave a RUNNING row with no runner."""

from __future__ import annotations

import asyncio

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.json_value import JsonValue
from crawlutron.service import job_runner
from crawlutron.service.job_liveness import revert_to_paused
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.safe_db import allow_on_loop
from tests._job_drivers import _seed_job
from tests._job_harnesses import make_job_store

ROOT = "http://example.test/root"
POLICY: dict[str, JsonValue] = {"limits": {"max_depth": 0, "max_pages": 0, "respect_robots": False}}


def _pending_row(store):
    return _seed_job(store, ROOT, POLICY, frontier=[ROOT])


def _paused_row(store):
    job = _pending_row(store)
    with allow_on_loop():
        assert store.set_status(job.job_id, JobStatus.PAUSED, expected=JobStatus.PENDING)
    return job


class TestResumeOwnsTheShutdownInvariant:
    async def test_resume_before_shutdown_never_claims(self, tmp_path, monkeypatch):
        """Kills the mutant that CASes PAUSED->RUNNING after shutdown was set."""
        store = make_job_store(tmp_path)
        job = _paused_row(store)
        shutdown = asyncio.Event()
        shutdown.set()
        claim_writes: list[object] = []
        real_status = store.aset_status

        async def _counted(*args, **kwargs):
            claim_writes.append(args)
            return await real_status(*args, **kwargs)

        spawned: list[str] = []
        monkeypatch.setattr(store, "aset_status", _counted)
        monkeypatch.setattr(job_runner, "start_job", lambda job_id, *a, **k: spawned.append(job_id))
        try:
            outcome = await job_runner.resume_job(
                job.job_id, store, CrawlerSettings.from_mapping({}), shutdown
            )
            assert outcome == "conflict", f"resume reported {outcome!r} after shutdown was set"
            assert claim_writes == [], "the refused resume still wrote a claim"
            row = await store.aload(job.job_id)
            assert row is not None and row.status is JobStatus.PAUSED and row.claimed_by is None
            resumed = await job_runner.resume_job(
                job.job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event()
            )
            assert resumed == "ok", f"the refused row was not resumable again: {resumed!r}"
            assert spawned == [job.job_id], "the second resume did not spawn its runner"
            row = await store.aload(job.job_id)
            assert row is not None and row.status is JobStatus.RUNNING and row.claimed_by is not None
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

    async def test_a_runner_spawned_after_shutdown_hands_the_resumed_row_back(self, tmp_path, monkeypatch):
        """Kills the mutant that strands a resumed row RUNNING with no runner."""
        store = make_job_store(tmp_path)
        job = _paused_row(store)
        shutdown = asyncio.Event()
        spawned: list[asyncio.Task[object]] = []
        real_start = job_runner.start_job

        def start_after_shutdown(job_id, *args, **kwargs):
            shutdown.set()
            task = real_start(job_id, *args, **kwargs)
            spawned.append(task)
            return task

        monkeypatch.setattr(job_runner, "start_job", start_after_shutdown)
        try:
            outcome = await job_runner.resume_job(
                job.job_id, store, CrawlerSettings.from_mapping({}), shutdown
            )
            assert outcome == "ok"
            assert spawned, "resume must have spawned the runner this test forces down"
            await spawned[0]
            row = await store.aload(job.job_id)
            assert row is not None and row.status is JobStatus.PAUSED, (
                f"the resumed row was left {row.status.value if row is not None else 'missing'} "
                "with no runner"
            )
            assert row.claimed_by is None
        finally:
            store.close()

    async def test_a_benign_hand_back_loss_by_the_runner_is_not_named(self, tmp_path, monkeypatch, caplog):
        """Kills the mutant that warns when another claimant legitimately owns the row."""
        store = make_job_store(tmp_path)
        job = _pending_row(store)
        shutdown = asyncio.Event()
        calls = 0
        real_status = store.aset_status

        async def _losing_status(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                claimed = await real_status(*args, **kwargs)
                shutdown.set()
                return claimed
            with allow_on_loop():
                assert store.claim_running(job.job_id, "thief", now=2**62)
            return await real_status(*args, **kwargs)

        monkeypatch.setattr(store, "aset_status", _losing_status)
        try:
            with caplog.at_level("WARNING", logger="crawlutron.service.job_liveness"):
                task = job_runner.start_job(job.job_id, store, CrawlerSettings.from_mapping({}), shutdown)
                await task
            assert not [r for r in caplog.records if "claim_hand_back_incomplete" in r.message]
            claim = await store.arunning_claim(job.job_id)
            assert claim is not None and claim[0] == "thief"
        finally:
            store.close()

    async def test_a_benign_resume_hand_back_loss_is_not_named(self, tmp_path, caplog):
        """Kills the mutant that warns when another owner legitimately holds the row."""
        store = make_job_store(tmp_path)
        job = _paused_row(store)
        with allow_on_loop():
            assert store.set_status(
                job.job_id,
                JobStatus.RUNNING,
                expected=JobStatus.PAUSED,
                claimed_by="owner",
                claim_now=1000.0,
            )
        try:
            with caplog.at_level("WARNING", logger="crawlutron.service.job_liveness"):
                reverted = await revert_to_paused(store, job.job_id, "not-the-owner")
            assert reverted is True
            assert not [r for r in caplog.records if "claim_hand_back_incomplete" in r.message]
        finally:
            store.close()

    async def test_a_stranded_resume_hand_back_is_named(self, tmp_path, caplog):
        """Kills the mutant that stays quiet when the row still names the abandoned claim."""
        store = make_job_store(tmp_path)
        job = _paused_row(store)
        token = "abandoning-owner"
        with allow_on_loop():
            assert store.set_status(
                job.job_id,
                JobStatus.RUNNING,
                expected=JobStatus.PAUSED,
                claimed_by=token,
                claim_now=1000.0,
            )
            assert store.delete(job.job_id)
        try:
            with caplog.at_level("WARNING", logger="crawlutron.service.job_liveness"):
                reverted = await revert_to_paused(store, job.job_id, token)
            assert reverted is False
            assert any("claim_hand_back_incomplete" in r.message for r in caplog.records), (
                "a hand-back that still owns the row must be named, not silently dropped"
            )
        finally:
            store.close()

    async def test_a_preclaimed_runner_shut_down_during_renew_returns_the_row(self, tmp_path, monkeypatch):
        """Kills the mutant that skips the post-renew hand-back for a preclaimed runner."""
        store = make_job_store(tmp_path)
        job = _paused_row(store)
        token = "resume-owner"
        with allow_on_loop():
            assert store.set_status(
                job.job_id,
                JobStatus.RUNNING,
                expected=JobStatus.PAUSED,
                claimed_by=token,
                claim_now=1000.0,
            )
        shutdown = asyncio.Event()
        renewals = 0
        real_renew = store.arenew_job_claim

        async def renew_then_shutdown(*args, **kwargs):
            nonlocal renewals
            renewals += 1
            renewed = await real_renew(*args, **kwargs)
            shutdown.set()
            return renewed

        monkeypatch.setattr(store, "arenew_job_claim", renew_then_shutdown)
        try:
            await job_runner.run_job(
                job.job_id,
                store,
                CrawlerSettings.from_mapping({}),
                shutdown,
                preclaimed=True,
                claim_token=token,
            )
            assert renewals == 1, "the runner renewed again after shutdown instead of handing back"
            claim = await store.arunning_claim(job.job_id)
            assert claim is not None and claim[0] is None and claim[2] == JobStatus.PAUSED.value
        finally:
            store.close()
