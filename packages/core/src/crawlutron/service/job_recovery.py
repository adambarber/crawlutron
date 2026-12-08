"""Startup and crash job recovery: retire orphans, resume whole-site rows."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import NamedTuple

from crawlutron.config.settings import CrawlerSettings
from crawlutron.runtime.logging_config import TRACEBACK, redact_traceback
from crawlutron.service.job_lifecycle import start_tracked_task
from crawlutron.storage.job_store import DEFAULT_JOB_CLAIM_SECONDS, JobKind, JobStatus, JobStore
from crawlutron.storage.safe_db import StorageError

# The spawn seam is injected so this module never imports the runner; it
# spawns a job the way ``crawlutron.service.job_runner.start_job`` does.
type _StartRunner = Callable[..., "asyncio.Task"]

_DRAIN_TASK_ID = "_recovery_backlog_drain"

_logger = logging.getLogger(__name__)


def _is_resumable_kind(kind: str) -> bool:
    """Whether a job of this kind can be resumed from its persisted frontier.

    One definition for both recovery seams; ``kind`` is never absent (the
    SQL coalesces the column to ``'whole_site'``)."""
    return kind == JobKind.WHOLE_SITE.value


async def recover_orphaned_running_jobs(
    job_store: JobStore,
    *,
    scan_limit: int | None = None,
    now: float | None = None,
    claim_seconds: float = DEFAULT_JOB_CLAIM_SECONDS,
) -> int:
    """Retire crash orphans: rewind the resumable, fail the rest.

    A RUNNING row with a fresh lease is a live foreign worker and is left alone. A one-shot
    boot scan may pass ``scan_limit=None``; the recurring tick always binds the pass.
    """
    recovered = 0
    at = time.time() if now is None else now
    running = await job_store.alist_jobs(statuses=(JobStatus.RUNNING.value,), limit=scan_limit)
    _warn_if_saturated("running", len(running), scan_limit)
    for summary in running:
        if await job_store.ais_job_claim_fresh(summary["job_id"], now=at, claim_seconds=claim_seconds):
            continue
        retired = JobStatus.PENDING if _is_resumable_kind(summary["kind"]) else JobStatus.FAILED
        if await job_store.aretire_orphan_running(
            summary["job_id"], retired, now=at, claim_seconds=claim_seconds
        ):
            recovered += 1
    return recovered


def _warn_if_saturated(status: str, scanned: int, limit: int | None) -> None:
    """A scan that hit its bound says so: a truncated pass is not a clean pass."""
    if limit is not None and scanned >= limit:
        _logger.warning(f"recovery_{status}_scan_saturated", extra={"scanned": scanned, "limit": limit})


def recovery_start_limit(settings: CrawlerSettings) -> int:
    """Boot recovery's runner cap: one runner per global slot."""
    return max(1, int(settings.global_concurrency))


async def _drain_backlog(
    backlog: list[str],
    live: set[asyncio.Task],
    limit: int,
    job_store: JobStore,
    settings: CrawlerSettings,
    shutdown_event: asyncio.Event,
    start_runner: _StartRunner,
) -> None:
    """Start queued backlog rows as recovery slots free, never above ``limit``.

    A set shutdown event starts nothing new: the grace window frees slots on purpose.
    """
    for job_id in backlog:
        if shutdown_event.is_set():
            return
        if len(live) >= limit:
            done, live = await asyncio.wait(live, return_when=asyncio.FIRST_COMPLETED)
            live -= done
        if shutdown_event.is_set():
            return
        live.add(start_runner(job_id, job_store, settings, shutdown_event))
    if live:
        # Hold the last slots until their runners exit so the drain never
        # outlives the work it queued.
        await asyncio.wait(live)


async def _retire_unresumable_pending(job_store: JobStore, job_id: str) -> None:
    """Fail a PENDING row of an unresumable kind: nothing else can pick it up."""
    if not await job_store.aset_status(job_id, JobStatus.FAILED, expected=JobStatus.PENDING):
        _logger.warning("recovery_cas_lost", extra={"job_id": job_id})


class _PendingPass(NamedTuple):
    """What one PENDING scan did: started rows, the backlog, and what it left."""

    started: int
    backlog: list[str]
    live: set[asyncio.Task]
    scanned: int
    skipped: int
    stopped: bool


async def _start_pending(
    job_store: JobStore,
    settings: CrawlerSettings,
    shutdown_event: asyncio.Event,
    start_runner: _StartRunner,
    *,
    limit: int,
    retire_unresumable: bool,
) -> _PendingPass:
    """Start resumable PENDING rows up to ``limit``; queue the rest for the drain."""
    started = 0
    skipped = 0
    live: set[asyncio.Task] = set()
    backlog: list[str] = []
    pending = await job_store.alist_jobs(statuses=(JobStatus.PENDING.value,), limit=limit)
    _warn_if_saturated("pending", len(pending), limit)
    if shutdown_event.is_set():
        # A runner started after shutdown pauses itself into PAUSED with no claim,
        # a state boot recovery never scans: leave the rows PENDING for next boot.
        return _PendingPass(started=0, backlog=[], live=set(), scanned=len(pending), skipped=0, stopped=True)
    for summary in pending:
        if not _is_resumable_kind(summary["kind"]):
            if retire_unresumable:
                await _retire_unresumable_pending(job_store, summary["job_id"])
            else:
                skipped += 1
            continue
        if len(live) >= limit:
            backlog.append(summary["job_id"])
            continue
        live.add(start_runner(summary["job_id"], job_store, settings, shutdown_event))
        started += 1
    return _PendingPass(
        started=started, backlog=backlog, live=live, scanned=len(pending), skipped=skipped, stopped=False
    )


async def recover_and_start_pending_jobs(
    job_store: JobStore,
    settings: CrawlerSettings,
    shutdown_event: asyncio.Event,
    start_runner: _StartRunner,
    *,
    now: float | None = None,
    claim_seconds: float = DEFAULT_JOB_CLAIM_SECONDS,
    retire_unresumable_pending: bool = True,
) -> int:
    """Retire crash orphans, then start resumable PENDING rows unless shutting down.

    ``start_runner`` is injected so recovery never imports the runner; the scan bound
    is the runner cap, and the return value counts runners spawned, not rows queued.
    """
    limit = recovery_start_limit(settings)
    rewound = await recover_orphaned_running_jobs(
        job_store, scan_limit=limit, now=now, claim_seconds=claim_seconds
    )
    # A shutdown pass owns no starts: the drain must not grow during teardown.
    if shutdown_event.is_set():
        return 0
    pending = await _start_pending(
        job_store,
        settings,
        shutdown_event,
        start_runner,
        limit=limit,
        retire_unresumable=retire_unresumable_pending,
    )
    if pending.backlog:
        # Queued rows wait for a slot instead of each spawning a runner now; the
        # drain rides the task registry so shutdown drains it.
        start_tracked_task(
            _DRAIN_TASK_ID,
            lambda: _drain_backlog(
                pending.backlog, pending.live, limit, job_store, settings, shutdown_event, start_runner
            ),
        )
    # Visibility for the row nobody can start: a pass that starts nothing while
    # rows wait is a claim gap, not a quiet tick.
    _logger.info(
        "recovery_pass",
        extra={
            "rewound": rewound,
            "started": pending.started,
            "queued": None if pending.stopped else len(pending.backlog),
            "unresumable_left": None if pending.stopped else pending.skipped,
            "scanned": pending.scanned,
            "stopped": pending.stopped,
        },
    )
    return pending.started


async def recover_at_startup(
    job_store: JobStore,
    settings: CrawlerSettings,
    shutdown_event: asyncio.Event,
    start_runner: _StartRunner,
) -> int:
    """Boot recovery that never refuses to serve: an error is logged, not raised.

    Repair is best-effort; a store failure leaves the rows for the next boot.
    """
    try:
        return await recover_and_start_pending_jobs(job_store, settings, shutdown_event, start_runner)
    except Exception as error:
        _logger.error(
            "startup_recovery_failed_service_starts_degraded",
            extra={TRACEBACK: redact_traceback(error)},
        )
        return 0


async def pause_for_recovery(job_store: JobStore, job_id: str, token: str, error: str | None) -> None:
    """Transition RUNNING to PAUSED so recovery resumes the job (claim preserved).

    Only the row's owner may pause it; the fail-safe hands the lease back only when the
    same token still holds it, so a store failure never clears a live successor's claim."""
    try:
        await job_store.aset_status(
            job_id,
            JobStatus.PAUSED,
            expected=JobStatus.RUNNING,
            error=error,
            claimed_by=token,
            require_owner=True,
        )
        return
    except StorageError as exc:
        _logger.error(
            "job_runner_pause_failed job_id=%s error=%r",
            job_id,
            exc,
            extra={TRACEBACK: redact_traceback(exc)},
        )
    try:
        await job_store.arelease_job_claim(job_id, token)
    except StorageError as exc:
        _logger.error(
            "job_runner_claim_clear_failed job_id=%s",
            job_id,
            extra={TRACEBACK: redact_traceback(exc)},
        )
