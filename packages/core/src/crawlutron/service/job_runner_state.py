"""Job state transitions shared by the runner's startup, loop and completion paths."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import replace

from crawlutron.service.job_lifecycle import shielded_with_naming
from crawlutron.service.job_liveness import hand_back_claim, return_claim
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, JobStatus, JobStore


async def load_and_claim(
    job_id: str,
    job_store: JobStore,
    *,
    preclaimed: bool,
    claim_token: str,
    claim_seconds: float,
    shutdown_event: asyncio.Event,
) -> CrawlJobState | None:
    job = await job_store.aclaim_state(job_id)
    if job is None:
        return None
    restore = JobStatus.PAUSED if preclaimed else JobStatus.PENDING
    if shutdown_event.is_set():
        if preclaimed:
            await hand_back_claim(job_store, job_id, claim_token, restore)
        return None
    now = time.time()
    settled = asyncio.Event()
    try:
        if preclaimed:
            if not await shielded_with_naming(
                job_store.arenew_job_claim(job_id, claim_token, now=now),
                lambda future: settled.set(),
            ):
                return None
        elif not await shielded_with_naming(
            job_store.aset_status(
                job_id,
                JobStatus.RUNNING,
                expected=JobStatus.PENDING,
                claimed_by=claim_token,
                claim_now=now,
                claim_seconds=claim_seconds,
            ),
            lambda future: settled.set(),
        ):
            return None
    except BaseException:
        # The claim write is thread-offloaded: a cancellation can land after it
        # committed, so return the row before the cancel propagates.
        await return_claim(
            lambda: hand_back_claim(job_store, job_id, claim_token, restore, settled=settled),
            job_id,
        )
        raise
    if shutdown_event.is_set():
        # The check and the claim are separated by awaits, so shutdown can land
        # between them: hand the row back instead of leaving it RUNNING unowned.
        await hand_back_claim(job_store, job_id, claim_token, restore)
        return None
    return replace(job, status=JobStatus.RUNNING, claimed_by=claim_token, claimed_at=now)


async def should_stop(
    job: CrawlJobState, job_id: str, job_store: JobStore, shutdown_event: asyncio.Event, *, claim_token: str
) -> bool:
    if job.status in {JobStatus.PAUSED, JobStatus.CANCELLED}:
        return True
    if shutdown_event.is_set():
        await job_store.asave(job)
        # A lost pause CAS is not a clean stop: the next claim renewal exits the loop.
        return await job_store.aset_status(
            job_id,
            JobStatus.PAUSED,
            expected=JobStatus.RUNNING,
            claimed_by=claim_token,
            require_owner=True,
            clear_claim=True,
        )
    return False


async def mark_complete_if_empty(
    job: CrawlJobState, job_id: str, job_store: JobStore, batch: Sequence[FrontierEntry], *, claim_token: str
) -> bool:
    if batch:
        return False
    await job_store.asave(job)
    return await job_store.aset_status(
        job_id,
        JobStatus.COMPLETED,
        expected=JobStatus.RUNNING,
        claimed_by=claim_token,
        require_owner=True,
        clear_claim=True,
    )
