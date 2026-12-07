"""Liveness doors a resume uses: retire a dead predecessor, hand a claim back.

A row must never stay RUNNING with no live runner, and no single stuck task may
decide the outcome: every wait here is bounded and every failure is named.
"""

from __future__ import annotations

import asyncio
import logging

from crawlutron.storage.job_store import JobStatus, JobStore
from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, NamedRegistry, ScopeRefused, TaskScope

logger = logging.getLogger(__name__)


async def predecessor_still_running(old: asyncio.Task, grace_seconds: float) -> bool:
    """Whether ``old`` is still live after ``grace_seconds``; True when it never ends.

    Shielded so the wait cannot retire ``old``; a retired predecessor counts as retired,
    while cancelling the prober itself still propagates.
    """
    try:
        await asyncio.wait_for(asyncio.shield(old), timeout=grace_seconds)
    except TimeoutError:
        return True
    except asyncio.CancelledError:
        if old.cancelled():
            return False
        raise
    except Exception:
        return False
    return False


async def retire_predecessor(old: asyncio.Task, grace_seconds: float) -> bool:
    """Stop a wedged predecessor through the door; False when it outlives the grace."""
    scope = TaskScope.process(
        registry=NamedRegistry("process:job-retire", Count(1), Duration(0.25)),
        grace=Grace(grace_seconds),
    )
    handle = scope.adopt(old)
    try:
        await scope.stop(handle, Grace(grace_seconds))
    except ScopeRefused:
        return False
    return True


async def revert_to_paused(job_store: JobStore, job_id: str, token: str) -> bool:
    """Hand a claimed row back as PAUSED so the caller can resume it again."""
    reverted = await job_store.aset_status(
        job_id,
        JobStatus.PAUSED,
        expected=JobStatus.RUNNING,
        claimed_by=token,
        require_owner=True,
        clear_claim=True,
    )
    if not reverted:
        logger.warning("resume_hand_back_lost", extra={"job_id": job_id})
    return reverted
