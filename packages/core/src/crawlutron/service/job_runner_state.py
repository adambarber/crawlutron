"""Job state transitions shared by the runner's startup, loop and completion paths."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from dataclasses import replace

from crawlutron.service.job_lifecycle import shielded_with_naming
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, JobStatus, JobStore

_logger = logging.getLogger(__name__)


def _log_hand_back(job_id: str, restore: JobStatus, future: asyncio.Future) -> None:
    """Name a hand-back that lost its CAS or failed after the caller was cancelled."""
    if not (not future.cancelled() and future.exception() is None and future.result()):
        _logger.warning(
            "claim_hand_back_incomplete",
            extra={"job_id": job_id, "restore": restore.value},
        )


async def _hand_back_claim(job_store: JobStore, job_id: str, token: str, restore: JobStatus) -> None:
    """Give an owned claim back as ``restore``; a cancellation cannot abort the write."""
    await shielded_with_naming(
        job_store.aset_status(
            job_id,
            restore,
            expected=JobStatus.RUNNING,
            claimed_by=token,
            require_owner=True,
            clear_claim=True,
        ),
        lambda future: _log_hand_back(job_id, restore, future),
    )


async def load_and_claim(
    job_id: str,
    job_store: JobStore,
    *,
    preclaimed: bool,
    claim_token: str,
    claim_seconds: float,
    shutdown_event: asyncio.Event,
) -> CrawlJobState | None:
    job = await job_store.aload(job_id)
    if job is None:
        return None
    restore = JobStatus.PAUSED if preclaimed else JobStatus.PENDING
    if shutdown_event.is_set():
        if preclaimed:
            await _hand_back_claim(job_store, job_id, claim_token, restore)
        return None
    now = time.time()
    if preclaimed:
        if not await job_store.arenew_job_claim(job_id, claim_token, now=now):
            return None
    elif not await job_store.aset_status(
        job_id,
        JobStatus.RUNNING,
        expected=JobStatus.PENDING,
        claimed_by=claim_token,
        claim_now=now,
        claim_seconds=claim_seconds,
    ):
        return None
    if shutdown_event.is_set():
        # The check and the claim are separated by awaits, so shutdown can land
        # between them: hand the row back instead of leaving it RUNNING unowned.
        await _hand_back_claim(job_store, job_id, claim_token, restore)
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
