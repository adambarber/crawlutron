"""#1155: a transient storage failure pauses a running job for recovery instead of failing it terminally."""

from __future__ import annotations

import asyncio
import logging

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.json_value import JsonValue
from crawlutron.models.result_record import ProducerEnvelope
from crawlutron.models.taxonomy import Classification
from crawlutron.service import job_runner
from crawlutron.service.job_liveness import claim_for_resume, revert_to_paused
from crawlutron.storage.job_store import DEFAULT_JOB_CLAIM_SECONDS, JobStatus, JobStore
from crawlutron.storage.safe_db import (
    StorageBusy,
    StorageError,
    StoreConnectionPoisoned,
    WriteRejected,
    allow_on_loop,
)
from tests._job_drivers import _seed_job
from tests._job_harnesses import ScriptedExecute, make_job_store
from tests._policy_factories import canonical
from tests._result_builders import engine_result

ROOT = "http://example.test/root"
POLICY: dict[str, JsonValue] = {"limits": {"max_depth": 0, "max_pages": 1, "respect_robots": False}}

#: A deep, sitemap-seeded policy: the one shape that seeds before the claim loop.
SEEDED_POLICY: dict[str, JsonValue] = {
    "limits": {"max_depth": 1, "max_pages": 5, "respect_robots": False},
    "discovery": {"robots": True, "sitemaps": True, "feeds": True},
}

#: The fixed retry bound in crawlutron.service.job_runner; the count assert
#: below pins the observed number against it (the mutation proof discriminates it).
_RETRY_ATTEMPTS = 3


class _FailingEngine:
    """Engine stand-in that fails every batch with one storage error and counts calls."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.calls = 0

    async def __call__(
        self, payload: object, *, settings: object, shutdown_event: object
    ) -> ProducerEnvelope:
        self.calls += 1
        raise self.error


class TestStorageFailurePausesForRecovery:
    async def test_storage_busy_in_the_claimed_loop_ends_paused_not_failed(self, tmp_path) -> None:
        """StorageError in _run_claimed_loop exhausts retries and ends PAUSED, never FAILED."""
        store = make_job_store(tmp_path)
        job = _seed_job(store, ROOT, POLICY, frontier=[ROOT])
        engine = _FailingEngine(StorageBusy("database is locked"))
        job_runner.install_execute_crawl(engine)
        try:
            await job_runner.run_job(job.job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event())
        finally:
            job_runner.reset_execute_crawl()
        finished = await store.aload(job.job_id)
        assert finished is not None
        assert finished.status is JobStatus.PAUSED
        assert finished.status is not JobStatus.FAILED

    async def test_db_write_timeout_pauses_for_recovery_not_failed(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An unknown-outcome db_write timeout pauses for boot rewind, never FAILED."""
        store = make_job_store(tmp_path)
        job = _seed_job(store, ROOT, POLICY, frontier=[ROOT])

        async def _unknown_write(txn, *, owner="", timeout_seconds=30.0):
            raise TimeoutError("orphaned txn outcome unknown")

        monkeypatch.setattr(store._container, "db_write", _unknown_write)
        await job_runner.run_job(job.job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event())
        finished = await store.aload(job.job_id)
        assert finished is not None
        assert finished.status is JobStatus.PAUSED
        assert finished.status is not JobStatus.FAILED
        assert finished.error is not None

    async def test_non_storage_exception_still_fails_terminal(self, tmp_path) -> None:
        """A non-storage exception keeps the pre-existing terminal-failure path."""
        store = make_job_store(tmp_path)
        job = _seed_job(store, ROOT, POLICY, frontier=[ROOT])
        job_runner.install_execute_crawl(_FailingEngine(ValueError("boom")))
        try:
            await job_runner.run_job(job.job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event())
        finally:
            job_runner.reset_execute_crawl()
        finished = await store.aload(job.job_id)
        assert finished is not None
        assert finished.status is JobStatus.FAILED

    async def test_pause_transition_raising_is_fail_safe_not_failed(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """If aset_status(PAUSED) itself raises StorageError the row stays RUNNING for recovery."""
        store = make_job_store(tmp_path)
        job = _seed_job(store, ROOT, POLICY, frontier=[ROOT])
        job_runner.install_execute_crawl(_FailingEngine(StorageBusy("database is locked")))
        real_aset_status = store.aset_status

        async def _failing_pause(
            job_id: str,
            new: JobStatus,
            *,
            expected: JobStatus | frozenset[JobStatus],
            error: str | None = None,
            claimed_by: str | None = None,
            claim_now: float | None = None,
            clear_claim: bool = False,
            claim_seconds: float = DEFAULT_JOB_CLAIM_SECONDS,
            require_owner: bool = False,
        ) -> bool:
            if new is JobStatus.PAUSED:
                raise StorageBusy("pause write locked")
            return await real_aset_status(
                job_id,
                new,
                expected=expected,
                error=error,
                claimed_by=claimed_by,
                claim_now=claim_now,
                clear_claim=clear_claim,
                claim_seconds=claim_seconds,
                require_owner=require_owner,
            )

        monkeypatch.setattr(store, "aset_status", _failing_pause)
        try:
            await job_runner.run_job(job.job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event())
        finally:
            job_runner.reset_execute_crawl()
        finished = await store.aload(job.job_id)
        assert finished is not None
        assert finished.status is JobStatus.RUNNING
        assert finished.status is not JobStatus.FAILED
        assert finished.claimed_by is None  # cleared so boot recovery rewinds the row

    @pytest.mark.parametrize(
        "error",
        [StorageBusy("locked"), StoreConnectionPoisoned("poisoned"), WriteRejected("rejected")],
    )
    async def test_every_storage_error_subclass_pauses_after_the_fixed_bound(
        self, tmp_path, error: StorageError
    ) -> None:
        """StorageBusy, StoreConnectionPoisoned and WriteRejected all exhaust the fixed bound then pause."""
        store = make_job_store(tmp_path)
        job = _seed_job(store, ROOT, POLICY, frontier=[ROOT])
        engine = _FailingEngine(error)
        job_runner.install_execute_crawl(engine)
        try:
            await job_runner.run_job(job.job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event())
        finally:
            job_runner.reset_execute_crawl()
        finished = await store.aload(job.job_id)
        assert finished is not None
        assert finished.status is JobStatus.PAUSED
        assert engine.calls == _RETRY_ATTEMPTS

    async def test_a_sitemap_seeded_job_still_pauses_after_a_retry(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Kills the mutant that seeds a retry from the snapshot the last pass spent.

        The attempt loop reuses one object, so without a reload the retry's seed save is
        fence-refused on the spent generation and the job never reaches its pause bound.
        """
        store = make_job_store(tmp_path)
        job = _seed_job(store, ROOT, SEEDED_POLICY, frontier=[ROOT])

        async def sitemap_candidates(root_url, context, container):
            return [ROOT]

        engine = _FailingEngine(StorageBusy("database is locked"))
        monkeypatch.setattr(job_runner, "fetch_job_sitemap_candidates", sitemap_candidates)
        job_runner.install_execute_crawl(engine)
        try:
            await job_runner.run_job(job.job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event())
        finally:
            job_runner.reset_execute_crawl()
        finished = await store.aload(job.job_id)
        assert finished is not None
        assert finished.status is JobStatus.PAUSED, (
            "a sitemap-seeded job that exhausted the storage-failure bound is still "
            f"{finished.status.value}: the retry's seed save was refused on the "
            "generation the previous pass spent, so the pause path never ran"
        )
        assert engine.calls == _RETRY_ATTEMPTS


class TestRefusedBatchSaveAbandonsTheBatch:
    async def test_a_fence_refused_batch_save_stops_the_loop_instead_of_writing_stale(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Kills the mutant that drops ``asave``'s verdict in ``_renew_claim_and_save``.

        The race is armed on the save that carries results, not a reload ordinal, so a new
        reload elsewhere cannot shift it; a refused save must abandon the batch.
        """
        store = make_job_store(tmp_path)
        job = _seed_job(store, ROOT, POLICY, frontier=[ROOT])
        job_runner.install_execute_crawl(
            ScriptedExecute(results=[engine_result(canonical(ROOT), Classification.rendered)])
        )
        real_save = store.asave
        armed = False
        sibling_generation = 0

        async def racing_save(job_state):
            nonlocal armed, sibling_generation
            if not armed and job_state.results:
                # The batch save is the first save carrying results: a sibling write
                # lands immediately before it, so the fence must refuse this one.
                armed = True
                sibling = await store.aload(job.job_id)
                assert sibling is not None
                assert await real_save(sibling) is True
                sibling_generation = sibling.generation
            return await real_save(job_state)

        monkeypatch.setattr(store, "asave", racing_save)
        try:
            await job_runner.run_job(job.job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event())
        finally:
            job_runner.reset_execute_crawl()
        finished = await store.aload(job.job_id)
        assert finished is not None
        assert finished.status is JobStatus.RUNNING, (
            "the batch save was fence-refused, yet the loop ran on and left the job "
            f"{finished.status.value}: a refused write must abandon the batch, never "
            "continue on the stale snapshot the fence already rejected"
        )
        assert finished.generation == sibling_generation, (
            "the runner wrote the row again after the fence refused it: it clobbered the "
            "sibling write at generation "
            f"{sibling_generation} from a snapshot the row had already moved past"
        )


class TestRefusedSitemapSeedAbandonsBeforeTheLoop:
    async def test_a_refused_sitemap_seed_save_skips_the_claim_loop(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Kills the mutant that saves the sitemap seed without checking its verdict.

        A refusal means the seeded frontier never reached the row, so the loop must
        not start and crawl from an un-seeded job.
        """
        store = make_job_store(tmp_path)
        job = _seed_job(store, ROOT, SEEDED_POLICY, frontier=[ROOT])
        scripted = ScriptedExecute(results=[engine_result(canonical(ROOT), Classification.rendered)])
        calls = 0

        async def counting(payload, *, settings, shutdown_event):
            nonlocal calls
            calls += 1
            return await scripted(payload, settings=settings, shutdown_event=shutdown_event)

        async def sitemap_candidates(root_url, context, container):
            return [ROOT]

        real_asave = store.asave
        seed_refused = False

        async def refusing_seed_save(job_state):
            nonlocal seed_refused
            if not seed_refused:
                seed_refused = True
                return False
            return await real_asave(job_state)

        monkeypatch.setattr(store, "asave", refusing_seed_save)
        monkeypatch.setattr(job_runner, "fetch_job_sitemap_candidates", sitemap_candidates)
        job_runner.install_execute_crawl(counting)
        try:
            await job_runner.run_job(job.job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event())
        finally:
            job_runner.reset_execute_crawl()
        assert calls == 0, (
            "the sitemap seed save was fence-refused, yet the claim loop ran and crawled "
            f"{calls} batch(es) from a row that never held the seeded frontier"
        )
        finished = await store.aload(job.job_id)
        assert finished is not None
        assert finished.status is JobStatus.RUNNING


#: The claim a pass holds while a resume takes the row, and the token it resumes under.
_STALE_TOKEN = "pass-that-lost-its-row"
_RESUME_TOKEN = "pass-that-resumed-it"


async def _row_witness(store: JobStore, job_id: str) -> tuple[object, ...]:
    """Everything a write under a dead token could move: the stored row, field by field."""
    row = await store.aload(job_id)
    assert row is not None, f"job {job_id} vanished from the store"
    return (
        row.status,
        row.claimed_by,
        row.generation,
        row.updated_at,
        tuple(entry.url.raw for entry in row.frontier),
        tuple(entry.url.raw for entry in row.in_flight),
        dict(row.stats),
    )


class _ReclaimedMidBatchEngine:
    """Hand the claim back, resume it under a new token, then fail the batch."""

    def __init__(self, store: JobStore, job_id: str, *, delete_row: bool = False) -> None:
        self.store = store
        self.job_id = job_id
        self.delete_row = delete_row
        self.calls = 0
        self.witness: tuple[object, ...] | None = None

    async def __call__(
        self, payload: object, *, settings: object, shutdown_event: object
    ) -> ProducerEnvelope:
        self.calls += 1
        handed_back = await revert_to_paused(self.store, self.job_id, _STALE_TOKEN)
        assert handed_back, "the stale pass must still hold the claim it hands back"
        resumed = await claim_for_resume(self.store, self.job_id, _RESUME_TOKEN, DEFAULT_JOB_CLAIM_SECONDS)
        assert resumed == "ok", f"the resume must take the row, it reported {resumed!r}"
        if self.delete_row:
            assert await self.store.adelete(self.job_id) is True
        else:
            # RUNNING again at the same generation: only the owner moved, as a hand-back leaves it.
            self.witness = await _row_witness(self.store, self.job_id)
        raise StorageBusy("database is locked")


class TestTheStalePassNeverSeedsTheResumedRow:
    async def test_a_reclaimed_row_refuses_the_stale_seed(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Kills deleting the ownership arm of the seed's reload guard.

        RED: a resumed row while a stale pass retries; QUIET: still claimed by that pass.
        The batch count cannot move: renew_claim refuses the stale token either way.
        """
        store = make_job_store(tmp_path)
        job = _seed_job(store, ROOT, SEEDED_POLICY, frontier=[ROOT])

        async def sitemap_candidates(root_url, context, container):
            return [ROOT]

        engine = _ReclaimedMidBatchEngine(store, job.job_id)
        monkeypatch.setattr(job_runner, "fetch_job_sitemap_candidates", sitemap_candidates)
        job_runner.install_execute_crawl(engine)
        try:
            await job_runner.run_job(
                job.job_id,
                store,
                CrawlerSettings.from_mapping({}),
                asyncio.Event(),
                claim_token=_STALE_TOKEN,
            )
        finally:
            job_runner.reset_execute_crawl()
        assert engine.witness is not None, "the batch never ran, so nothing was reclaimed"
        after = await _row_witness(store, job.job_id)
        assert after == engine.witness, (
            "the pass that lost its claim to a resume still wrote the row: its retry's "
            "seed save passed the fence because the generation had not moved, so the "
            "resumed runner is left one generation behind on its own row"
        )


class TestTheDeletedRowNeverSeedsThroughAStalePass:
    async def test_a_row_deleted_mid_batch_refuses_the_stale_seed(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Kills narrowing the reload guard to its ownership arm alone.

        RED: the row vanishes while a stale pass retries; QUIET: still claimed by that
        pass. The swallowed-error record discriminates them; the batch count is invariant.
        """
        store = make_job_store(tmp_path)
        job = _seed_job(store, ROOT, SEEDED_POLICY, frontier=[ROOT])

        async def sitemap_candidates(root_url, context, container):
            return [ROOT]

        engine = _ReclaimedMidBatchEngine(store, job.job_id, delete_row=True)
        monkeypatch.setattr(job_runner, "fetch_job_sitemap_candidates", sitemap_candidates)
        job_runner.install_execute_crawl(engine)
        try:
            with caplog.at_level(logging.ERROR):
                await job_runner.run_job(
                    job.job_id,
                    store,
                    CrawlerSettings.from_mapping({}),
                    asyncio.Event(),
                    claim_token=_STALE_TOKEN,
                )
        finally:
            job_runner.reset_execute_crawl()
        assert await store.aload(job.job_id) is None, (
            "the pass that lost its row wrote it back: a caller's delete must not be undone "
            "by a retry that never held the row again"
        )
        failed = [r.getMessage() for r in caplog.records if "job_runner_failed" in r.getMessage()]
        assert not failed, (
            f"the pass whose row had vanished errored instead of returning: {failed} says it "
            "fell through the guard and threw on a row that is no longer there"
        )


class TestTheSeedNeverErasesTheResumedRows:
    async def test_a_resumed_seed_keeps_the_rows_the_pause_persisted(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Kills `job = reloaded` and either dropped accumulator of the carry.

        RED: a resumed seed save over persisted rows; QUIET: a first pass over none.
        Each table is read back from the store, never from the object the save wrote.
        """
        store = make_job_store(tmp_path)
        earlier = canonical("http://example.test/earlier")
        job = _seed_job(store, ROOT, SEEDED_POLICY)
        job.visited.add(earlier)
        job.results = [{"url": earlier.raw, "status": "completed"}]
        with allow_on_loop():
            store.save(job)
            store.set_status(job.job_id, JobStatus.PAUSED, expected=JobStatus.PENDING, clear_claim=True)
        resumed = await claim_for_resume(store, job.job_id, _RESUME_TOKEN, DEFAULT_JOB_CLAIM_SECONDS)
        assert resumed == "ok", f"the resume must take the paused row, it reported {resumed!r}"
        persisted = await store.aload(job.job_id)
        assert persisted is not None
        assert list(persisted.visited) == [earlier] and len(persisted.results) == 1, (
            "the pre-pause save never persisted both accumulators, so an empty row "
            "below would prove nothing about the seed save"
        )

        async def sitemap_candidates(root_url, context, container):
            return []

        engine = _FailingEngine(StorageBusy("the resumed seed must stop before the loop"))
        monkeypatch.setattr(job_runner, "fetch_job_sitemap_candidates", sitemap_candidates)
        job_runner.install_execute_crawl(engine)
        try:
            await job_runner.run_job(
                job.job_id,
                store,
                CrawlerSettings.from_mapping({}),
                asyncio.Event(),
                preclaimed=True,
                claim_token=_RESUME_TOKEN,
            )
        finally:
            job_runner.reset_execute_crawl()
        after = await store.aload(job.job_id)
        assert after is not None
        assert [row.get("url") for row in after.results] == [earlier.raw], (
            "the seed save ERASED the results table: it wrote the reload's empty "
            f"accumulators over the row the pause persisted, leaving {after.results}"
        )
        assert list(after.visited) == [earlier], (
            "the seed save ERASED the visited table: pop_frontier derives capacity "
            f"from it, so the resumed job re-spends its whole page budget ({list(after.visited)})"
        )
