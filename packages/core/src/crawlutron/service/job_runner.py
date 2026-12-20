"""Background whole-site job runner for ``/v1/jobs``."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Final, cast

from crawlutron.admission.admission import JobAdmissionContext, admit_job_links, fetch_job_sitemap_candidates
from crawlutron.admission.occupied import OccupiedSet
from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.policy_manifest import PolicyDecisionLog
from crawlutron.models.result_record import ProducerEnvelope
from crawlutron.runtime import process_state
from crawlutron.service import effects as _effects
from crawlutron.service.crawl_executor import execute_crawl as _real_execute_crawl
from crawlutron.service.effects import CrawlClaimResult, EffectContainer, EffectOutcome, run_crawl_with_claim
from crawlutron.service.job_batch import absorb_batch
from crawlutron.service.job_frontier import (
    BATCH_SIZE,
    job_batch_timeout_seconds,
    job_engine_payload,
    pop_frontier,
)
from crawlutron.service.job_known import known_for_candidates
from crawlutron.service.job_lease_keeper import LeaseKeeper, renew_claim
from crawlutron.service.job_lifecycle import (
    cancel_all_tasks,
    cancel_job_task,
    is_running,
    shutdown_job_runner,
    start_tracked_task,
    tracked_task,
)
from crawlutron.service.job_liveness import (
    claim_for_resume,
    hand_back_claim,
    predecessor_still_running,
    retire_predecessor,
    return_claim,
    revert_to_paused,
)
from crawlutron.service.job_recovery import (
    pause_for_recovery,
    recover_and_start_pending_jobs,
    recover_orphaned_running_jobs,
)
from crawlutron.service.job_runner_lease import new_claim_token
from crawlutron.service.job_runner_state import (
    load_and_claim,
    mark_complete_if_empty,
    should_stop,
)
from crawlutron.storage.job_store import (
    DEFAULT_JOB_CLAIM_SECONDS,
    CrawlJobState,
    FrontierEntry,
    JobStatus,
    JobStore,
)
from crawlutron.storage.safe_db import StorageError
from crawlutron.transport.robots import FetchAndDecode
from safe_url.normalized_url import NormalizedUrl, admit_or_none
from safe_url.url_redaction import redact_urls_in_text

logger = logging.getLogger(__name__)

_STORAGE_RETRY_ATTEMPTS: Final[int] = 3  # then PAUSED for recovery, never terminal FAILED
_STORAGE_RETRY_BACKOFF_SECONDS: Final[float] = 0.01


ExecuteCrawl = Callable[..., Awaitable[ProducerEnvelope]]


def _scrubbed(error: str) -> str:
    return redact_urls_in_text(error)


_execute_crawl: ExecuteCrawl = _real_execute_crawl


def install_execute_crawl(fn: ExecuteCrawl) -> None:
    global _execute_crawl
    _execute_crawl = fn


async def arecord_terminal_failure(
    job_store: JobStore, job_id: str, error: str, *, claimed_by: str | None = None
) -> bool:
    scrubbed = _scrubbed(error)
    if claimed_by is not None:
        return await job_store.aset_status(
            job_id,
            JobStatus.FAILED,
            expected=JobStatus.RUNNING,
            error=scrubbed,
            claimed_by=claimed_by,
            require_owner=True,
            clear_claim=True,
        )
    return await job_store.aset_status(job_id, JobStatus.FAILED, expected=JobStatus.RUNNING, error=scrubbed)


def reset_execute_crawl() -> None:
    global _execute_crawl
    _execute_crawl = _real_execute_crawl


def _has() -> bool:
    """Whether a non-default execute_crawl is installed (leaked state)."""
    return _execute_crawl is not _real_execute_crawl


process_state.register(__name__, reset_execute_crawl, _has)


async def _seed_job_sitemaps(
    job: CrawlJobState, context: JobAdmissionContext, container: EffectContainer, job_store: JobStore
) -> None:
    try:
        candidates = await fetch_job_sitemap_candidates(job.root_url, context, container)
    except Exception:
        logger.warning("sitemap_seed_failed", extra={"job_id": job.job_id})
        return
    known = await known_for_candidates(job_store, job, candidates, context)
    decisions = PolicyDecisionLog.from_manifest(job.policy_manifest)
    outcome = await admit_job_links(
        job, candidates, source_depth=-1, context=context, known=known, decisions=decisions
    )
    manifest = decisions.manifest()
    if manifest.decision_count:
        job.policy_manifest = manifest
    job.stats["total_discovered"] = job.stats.get("total_discovered", 0) + outcome.accepted


def _resolve_redirects(
    items: Sequence[EngineCrawlResult], resolved: dict[NormalizedUrl, EngineCrawlResult]
) -> None:
    for produced in items:
        for key in (produced.final_url, produced.normalized_url):
            if key is not None:
                resolved.setdefault(key, produced)


def _resolved_items(
    items: Sequence[EngineCrawlResult], host_policy
) -> dict[NormalizedUrl, EngineCrawlResult]:
    resolved: dict[NormalizedUrl, EngineCrawlResult] = {}
    for produced in items:
        admitted = admit_or_none(produced.original_url, policy=host_policy)
        if admitted is not None:
            resolved.setdefault(admitted, produced)
    _resolve_redirects(items, resolved)
    return resolved


async def _renew_claim_and_save(job_store: JobStore, job_id: str, token: str, job: CrawlJobState) -> bool:
    """Renew the claim, then persist; False when the claim or the row fence refused.

    A refused save abandons the batch rather than ticking over a stale snapshot.
    """
    if await renew_claim(job_store, job_id, token) is False:
        return False
    return await job_store.asave(job)


async def _absorb_claim(
    job: CrawlJobState,
    batch: Sequence[FrontierEntry],
    claim: CrawlClaimResult,
    resolved: dict[NormalizedUrl, EngineCrawlResult],
    context: JobAdmissionContext,
    known: set[NormalizedUrl] | OccupiedSet,
) -> None:
    await absorb_batch(
        job,
        batch,
        resolved,
        context,
        known,
        timed_out=claim.outcome is EffectOutcome.TIMED_OUT,
        claim_manifest=claim.policy_manifest,
    )


async def _run_batch(
    job: CrawlJobState,
    batch: Sequence[FrontierEntry],
    context: JobAdmissionContext,
    *,
    settings: CrawlerSettings,
    shutdown_event: asyncio.Event,
    container: EffectContainer,
    job_store: JobStore,
    job_id: str,
    token: str,
) -> CrawlJobState | None:
    """Run one batch under its policy-derived bound and absorb what it resolved.

    None means the claim was lost, the job paused or cancelled, or the state could not reload.
    """
    payload = job_engine_payload(job, batch)
    timeout = job_batch_timeout_seconds(payload)

    # The default binds this batch's payload: the closure must not read the
    # loop variable, and the payload chokepoint checks the builder's name.
    async def _crawl_op(payload: CrawlRequest = payload) -> object:
        return await _execute_crawl(payload, settings=settings, shutdown_event=shutdown_event)

    claim = await run_crawl_with_claim(
        container, _crawl_op, batch[0].url.raw, timeout, job_store, job_id, token
    )
    if claim.outcome not in (EffectOutcome.SUCCESS, EffectOutcome.TIMED_OUT):
        _effects.raise_for_effect_failure(claim)
    reloaded = await job_store.areload_state(job_id, frontier_limit=BATCH_SIZE)
    if reloaded is None or reloaded.claimed_by != token:
        return None
    job = reloaded
    resolved = _resolved_items(cast("Sequence[EngineCrawlResult]", claim.items), job.host_policy)
    candidates = [link for item in resolved.values() for link in item.discovered_links]
    known = await known_for_candidates(job_store, job, candidates, context)
    if job.status in {JobStatus.PAUSED, JobStatus.CANCELLED}:
        if job.in_flight:
            await _absorb_claim(job, batch, claim, resolved, context, known)
            await job_store.asave(job)
        return None
    if not claim.still_owned or job.status is not JobStatus.RUNNING:
        return None
    await _absorb_claim(job, batch, claim, resolved, context, known)
    if not await _renew_claim_and_save(job_store, job_id, token, job):
        return None
    return job


async def _run_claimed_loop(
    job,
    job_id: str,
    job_store: JobStore,
    settings: CrawlerSettings,
    shutdown_event: asyncio.Event,
    context,
    token: str,
    container: EffectContainer,
    priority: Callable[[FrontierEntry], float] | None = None,
) -> None:
    while True:
        if await renew_claim(job_store, job_id, token) is False:
            return
        # A ranker needs the whole queue; the window is the FIFO fast path only.
        frontier_limit = None if priority is not None else BATCH_SIZE
        state = await job_store.areload_state(job_id, frontier_limit=frontier_limit)
        if state is None:
            return
        job = state
        if await should_stop(job, job_id, job_store, shutdown_event, claim_token=token):
            return
        # A caller-supplied ranker reorders the pop; None drains FIFO unchanged.
        batch = pop_frontier(job, priority=priority)
        if await mark_complete_if_empty(job, job_id, job_store, batch, claim_token=token):
            return
        if not job.in_flight:
            job.in_flight = list(batch)
        if not await _renew_claim_and_save(job_store, job_id, token, job):
            return
        updated = await _run_batch(
            job,
            batch,
            context,
            settings=settings,
            shutdown_event=shutdown_event,
            container=container,
            job_store=job_store,
            job_id=job_id,
            token=token,
        )
        if updated is None:
            return
        job = updated


async def _run_job_body(
    job: CrawlJobState,
    job_id: str,
    job_store: JobStore,
    settings: CrawlerSettings,
    shutdown_event: asyncio.Event,
    fetch_and_decode: FetchAndDecode | None,
    token: str,
    priority: Callable[[FrontierEntry], float] | None = None,
) -> None:
    """One job attempt: context, optional sitemap seed, claim loop.
    Retried on StorageError, resuming each pass from the persisted row."""
    context = JobAdmissionContext.create(job.policy, job.tier, settings, fetch_and_decode)
    container = EffectContainer()
    if context.max_depth > 0 and context.seed_sitemaps:
        # The attempt loop hands one object to every pass, and a previous pass spent
        # its generation on this save, so re-read: the fence must judge this pass.
        reloaded = await job_store.areload_state(job_id)
        if reloaded is None or reloaded.claimed_by != token:
            return
        # The reload carries only counters and pending deltas; the tables are the history.
        job = reloaded
        await _seed_job_sitemaps(job, context, container, job_store)
        if not await job_store.asave(job):
            # A refusal from a fresh snapshot means the caller deleted the row
            # between the reload and this write.
            return
    await _run_claimed_loop(
        job, job_id, job_store, settings, shutdown_event, context, token, container, priority=priority
    )


async def run_job(
    job_id: str,
    job_store: JobStore,
    settings: CrawlerSettings,
    shutdown_event: asyncio.Event,
    fetch_and_decode: FetchAndDecode | None = None,
    *,
    preclaimed: bool = False,
    claim_token: str | None = None,
    claim_seconds: float = DEFAULT_JOB_CLAIM_SECONDS,
    priority: Callable[[FrontierEntry], float] | None = None,
) -> None:
    token = claim_token or new_claim_token(job_id)
    job = await load_and_claim(
        job_id,
        job_store,
        preclaimed=preclaimed,
        claim_token=token,
        claim_seconds=claim_seconds,
        shutdown_event=shutdown_event,
    )
    if job is None:
        return
    # One keeper renews for the job's whole life: a batch outlives the claim bound.
    keeper = LeaseKeeper(job_store, job_id, token, claim_seconds=claim_seconds)
    try:
        last_error: StorageError | TimeoutError | None = None
        for _attempt in range(_STORAGE_RETRY_ATTEMPTS):
            try:
                await _run_job_body(
                    job,
                    job_id,
                    job_store,
                    settings,
                    shutdown_event,
                    fetch_and_decode,
                    token,
                    priority=priority,
                )
                return
            except (StorageError, TimeoutError) as exc:
                last_error = exc
                if isinstance(exc, TimeoutError) or _attempt + 1 == _STORAGE_RETRY_ATTEMPTS:
                    break
                await asyncio.sleep(_STORAGE_RETRY_BACKOFF_SECONDS)
        await pause_for_recovery(
            job_store, job_id, token, _scrubbed(str(last_error)) if last_error is not None else None
        )
        return
    except Exception as exc:
        logger.error(
            "job_runner_failed",
            extra={"job_id": redact_urls_in_text(job_id), "error": redact_urls_in_text(str(exc))},
        )
        await arecord_terminal_failure(job_store, job_id, str(exc), claimed_by=token)
    finally:
        await keeper.aclose()


async def _transition(
    job_store: JobStore,
    job_id: str,
    to: JobStatus,
    *,
    expected: JobStatus | frozenset[JobStatus],
    clear_claim: bool = False,
) -> str:
    if await job_store.aset_status(job_id, to, expected=expected, clear_claim=clear_claim):
        return "ok"
    return "missing" if await job_store.aload(job_id) is None else "conflict"


def reset_job_runner() -> None:
    cancel_all_tasks()
    reset_execute_crawl()


def start_job(
    job_id: str,
    job_store: JobStore,
    settings: CrawlerSettings,
    shutdown_event: asyncio.Event,
    *,
    preclaimed: bool = False,
    claim_token: str | None = None,
    claim_seconds: float = DEFAULT_JOB_CLAIM_SECONDS,
) -> asyncio.Task:
    token = claim_token or new_claim_token(job_id)
    return start_tracked_task(
        job_id,
        lambda: run_job(
            job_id,
            job_store,
            settings,
            shutdown_event,
            preclaimed=preclaimed,
            claim_token=token,
            claim_seconds=claim_seconds,
        ),
    )


async def pause_job(job_id: str, job_store: JobStore) -> str:
    return await _transition(job_store, job_id, JobStatus.PAUSED, expected=JobStatus.RUNNING)


async def resume_job(
    job_id: str,
    job_store: JobStore,
    settings: CrawlerSettings,
    shutdown_event: asyncio.Event,
    wedge_grace_seconds: float = 5.0,
    claim_seconds: float = DEFAULT_JOB_CLAIM_SECONDS,
) -> str:
    if shutdown_event.is_set():
        return "conflict"
    token = new_claim_token(job_id)
    outcome = await claim_for_resume(job_store, job_id, token, claim_seconds)
    if outcome != "ok":
        return outcome
    if shutdown_event.is_set():
        # The CAS won after shutdown was set: hand the row back before reporting.
        await revert_to_paused(job_store, job_id, token)
        return "conflict"
    old = tracked_task(job_id)
    if old is not None:
        try:
            if await predecessor_still_running(old, wedge_grace_seconds):
                if not await retire_predecessor(old, wedge_grace_seconds):
                    # Predecessor still running; do not start a duplicate runner.
                    # Revert status to PAUSED so the caller can retry later.
                    await revert_to_paused(job_store, job_id, token)
                    return "busy"
        except BaseException:
            # A caller cancelled mid-retire gets its claim back as PAUSED rather
            # than leaving a RUNNING row whose runner never started.
            await return_claim(lambda: hand_back_claim(job_store, job_id, token, JobStatus.PAUSED), job_id)
            raise
    start_job(
        job_id,
        job_store,
        settings,
        shutdown_event,
        preclaimed=True,
        claim_token=token,
        claim_seconds=claim_seconds,
    )
    return "ok"


async def cancel_job(job_id: str, job_store: JobStore) -> str:
    """Cancel a job and stop its runner: the CAS owns the row, this owns the task.

    The transition releases the lease it ends, so no boot recovery or sweep pass
    sees a CANCELLED row claiming, and no batch runs after the row said cancelled.
    """
    outcome = await _transition(
        job_store,
        job_id,
        JobStatus.CANCELLED,
        expected=frozenset({JobStatus.RUNNING, JobStatus.PAUSED, JobStatus.PENDING}),
        clear_claim=True,
    )
    if outcome == "ok":
        cancel_job_task(job_id)
    return outcome


__all__ = [
    "BATCH_SIZE",
    "cancel_job",
    "cancel_job_task",
    "install_execute_crawl",
    "is_running",
    "pause_job",
    "recover_and_start_pending_jobs",
    "recover_orphaned_running_jobs",
    "reset_job_runner",
    "resume_job",
    "run_job",
    "shutdown_job_runner",
    "start_job",
    "start_tracked_task",
]
