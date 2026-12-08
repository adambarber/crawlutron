"""Liveness doors a resume uses: retire a dead predecessor, hand a claim back.

A row must never stay RUNNING with no live runner, and no single stuck task may
decide the outcome: every wait here is bounded and every failure is named.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from crawlutron.service.job_lifecycle import shielded_with_naming
from crawlutron.storage.job_store import JobStatus, JobStore
from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, NamedRegistry, ScopeRefused, TaskScope
from safe_url.url_redaction import redact_urls_in_text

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


async def _hand_back_write(
    job_store: JobStore,
    job_id: str,
    token: str,
    restore: JobStatus,
    settled: asyncio.Event | None,
) -> bool:
    """CAS the claim back after any queued claim write has settled."""
    if settled is not None:
        await settled.wait()
    handed_back = await job_store.aset_status(
        job_id,
        restore,
        expected=JobStatus.RUNNING,
        claimed_by=token,
        require_owner=True,
        clear_claim=True,
    )
    if handed_back:
        return True
    claim = await job_store.arunning_claim(job_id)
    return claim is None or claim[0] != token


def _log_hand_back(job_id: str, restore: JobStatus, future: asyncio.Future) -> None:
    """Name a hand-back that lost its claim or failed after the caller was cancelled."""
    if not (not future.cancelled() and future.exception() is None and future.result()):
        logger.warning(
            "claim_hand_back_incomplete",
            extra={"job_id": redact_urls_in_text(job_id), "restore": restore.value},
        )


async def hand_back_claim(
    job_store: JobStore,
    job_id: str,
    token: str,
    restore: JobStatus,
    *,
    settled: asyncio.Event | None = None,
) -> bool:
    """Give an owned claim back as ``restore``; a cancellation cannot abort the write.

    ``settled`` orders the CAS behind a queued claim write; True means the claim is
    no longer ours (returned, lost to another owner, or gone), never that a write ran.
    """
    return await shielded_with_naming(
        _hand_back_write(job_store, job_id, token, restore, settled),
        lambda future: _log_hand_back(job_id, restore, future),
    )


async def return_claim(hand_back: Callable[[], Awaitable[bool]], job_id: str) -> None:
    """Hand a claim back after an escape: a second cancel never replaces the original."""
    try:
        await hand_back()
    except asyncio.CancelledError:
        logger.warning("claim_hand_back_await_cancelled", extra={"job_id": redact_urls_in_text(job_id)})
    except Exception as error:
        logger.warning(
            "claim_hand_back_failed",
            extra={"job_id": redact_urls_in_text(job_id), "error": type(error).__name__},
        )


async def claim_for_resume(job_store: JobStore, job_id: str, token: str, claim_seconds: float) -> str:
    """Claim a PAUSED row for ``token``; a cancellation returns the claim as PAUSED."""
    settled = asyncio.Event()
    try:
        if await shielded_with_naming(
            job_store.aset_status(
                job_id,
                JobStatus.RUNNING,
                expected=JobStatus.PAUSED,
                claimed_by=token,
                claim_now=time.time(),
                claim_seconds=claim_seconds,
            ),
            lambda future: settled.set(),
        ):
            return "ok"
        return "missing" if await job_store.aload(job_id) is None else "conflict"
    except BaseException:
        await return_claim(
            lambda: hand_back_claim(job_store, job_id, token, JobStatus.PAUSED, settled=settled),
            job_id,
        )
        raise


async def revert_to_paused(job_store: JobStore, job_id: str, token: str) -> bool:
    """Hand a claimed row back as PAUSED so the caller can resume it again.

    True means the claim is settled, not that this call wrote the row.
    """
    return await hand_back_claim(job_store, job_id, token, JobStatus.PAUSED)
