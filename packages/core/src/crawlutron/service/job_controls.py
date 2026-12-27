"""Pause, resume and cancel controls for whole-site jobs, split from job_runner."""

from __future__ import annotations

import asyncio

from crawlutron.config.settings import CrawlerSettings
from crawlutron.service import job_runner
from crawlutron.service.job_lifecycle import cancel_job_task
from crawlutron.service.job_liveness import (
    claim_for_resume,
    hand_back_claim,
    predecessor_still_running,
    return_claim,
    revert_to_paused,
)
from crawlutron.service.job_runner_lease import new_claim_token
from crawlutron.storage.job_store import DEFAULT_JOB_CLAIM_SECONDS, JobStatus, JobStore

__all__ = ["cancel_job", "pause_job", "resume_job"]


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
    old = job_runner.tracked_task(job_id)
    if old is not None:
        try:
            if await predecessor_still_running(old, wedge_grace_seconds):
                if not await job_runner.retire_predecessor(old, wedge_grace_seconds):
                    # Predecessor still running; do not start a duplicate runner.
                    # Revert status to PAUSED so the caller can retry later.
                    await revert_to_paused(job_store, job_id, token)
                    return "busy"
        except BaseException:
            # A caller cancelled mid-retire gets its claim back as PAUSED rather
            # than leaving a RUNNING row whose runner never started.
            await return_claim(lambda: hand_back_claim(job_store, job_id, token, JobStatus.PAUSED), job_id)
            raise
    start_job = job_runner.start_job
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
