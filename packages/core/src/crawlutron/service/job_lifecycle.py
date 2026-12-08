"""Job runner task lifecycle: the task registry and its spawn/cancel/drain seams."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from crawlutron.runtime import process_state
from safe_url.url_redaction import redact_urls_in_text

logger = logging.getLogger(__name__)


_tasks: dict[str, asyncio.Task] = {}


def _reset() -> None:
    """Cancel every registered task and empty the registry (registry route)."""
    cancel_all_tasks()


def _has() -> bool:
    """Whether any task is still registered."""
    return bool(_tasks)


process_state.register(__name__, _reset, _has)


def shielded_with_naming(coro: Awaitable, on_done: Callable[[asyncio.Future], None]) -> asyncio.Future:
    """A shielded write whose inner task names its own post-cancel failure."""
    inner = asyncio.ensure_future(coro)
    inner.add_done_callback(on_done)
    return asyncio.shield(inner)


def is_running(job_id: str) -> bool:
    task = _tasks.get(job_id)
    return task is not None and not task.done()


def tracked_task(job_id: str) -> asyncio.Task | None:
    """The live task registered for ``job_id``, or ``None`` when none/finished.

    Lets a supervisor await the exact task owning a job instead of polling.
    """
    task = _tasks.get(job_id)
    return task if task is not None and not task.done() else None


#: How long runners get to observe the shutdown event and persist PAUSED.
SHUTDOWN_GRACE_SECONDS = 5.0
#: How long the cancelled batch may take to settle before the drain abandons it.
SHUTDOWN_SETTLE_SECONDS = 5.0
#: Worst-case runner drain the container stop grace must cover.
SHUTDOWN_DRAIN_BUDGET_SECONDS = SHUTDOWN_GRACE_SECONDS + 2 * SHUTDOWN_SETTLE_SECONDS


async def _settle(
    tracked: list[tuple[str, asyncio.Task]], *, timeout: float
) -> list[tuple[str, asyncio.Task]]:
    """Wait ``timeout`` for tracked tasks; return the pairs still running.

    The caller decides what an unsettled task means (cancel, name, abandon).
    """
    _done, unsettled = await asyncio.wait([task for _job_id, task in tracked], timeout=timeout)
    return [(job_id, task) for job_id, task in tracked if task in unsettled]


def _name_task_failures(tracked: list[tuple[str, asyncio.Task]]) -> None:
    """Retrieve and name every tracked task that ended with an exception."""
    for job_id, task in tracked:
        if task.done() and not task.cancelled() and task.exception() is not None:
            logger.warning("job_runner_shutdown_task_error", extra={"job_id": redact_urls_in_text(job_id)})


def _name_abandoned(unsettled: list[tuple[str, asyncio.Task]]) -> None:
    """Name every task the settle bound gave up on; its row claim stays with it."""
    for job_id, _task in unsettled:
        logger.warning("job_runner_shutdown_task_abandoned", extra={"job_id": redact_urls_in_text(job_id)})


async def shutdown_job_runner(
    *,
    grace_seconds: float = SHUTDOWN_GRACE_SECONDS,
    settle_seconds: float = SHUTDOWN_SETTLE_SECONDS,
) -> None:
    """Drain every job task: bounded grace, then cancel, then a bounded settle.

    Runners get ``grace_seconds`` to observe shutdown and persist PAUSED; the
    cancelled batch then shares ``settle_seconds`` before stragglers are abandoned.
    """
    tracked = list(_tasks.items())
    _tasks.clear()  # taken up front: anything registered meanwhile is seen below, never erased
    if tracked:
        await _settle(tracked, timeout=grace_seconds)
        for _job_id, task in tracked:
            if not task.done():
                task.cancel()
        _name_abandoned(await _settle(tracked, timeout=settle_seconds))
    _name_task_failures(tracked)
    deadline = asyncio.get_running_loop().time() + settle_seconds
    remaining = max(0.0, deadline - asyncio.get_running_loop().time())
    while _tasks and remaining > 0.0:
        late = list(_tasks.items())
        _tasks.clear()
        for _job_id, task in late:
            task.cancel()
        _name_abandoned(await _settle(late, timeout=remaining))
        _name_task_failures(late)
        remaining = max(0.0, deadline - asyncio.get_running_loop().time())
    for _job_id, task in _tasks.items():
        task.cancel()
    _name_abandoned(list(_tasks.items()))
    _tasks.clear()
    # A cancellation can land after a job's terminal write but before its webhook
    # POST; drain the shielded deliveries so that callback is never dropped at exit.
    from crawlutron.service.webhooks import drain_webhook_deliveries

    await drain_webhook_deliveries()


def cancel_all_tasks() -> None:
    """Cancel every registered task and clear the registry, without awaiting.

    The registry-owned teardown primitive; ``crawlutron.service.job_runner`` layers its
    execute-crawl reset on top of this; that reset moved there.
    """
    for task in list(_tasks.values()):
        task.cancel()
    _tasks.clear()


def start_tracked_task(
    job_id: str,
    factory: Callable[[], Awaitable[object]],
) -> asyncio.Task:
    """Spawn ``factory()`` as the task owning ``job_id``, or return live one.

    One registry means one drain and one cancel path; the factory runs only
    once a slot is free.
    """
    existing = _tasks.get(job_id)
    if existing is not None and not existing.done():
        return existing
    holder: list[asyncio.Task] = []

    def release(t: asyncio.Task) -> None:
        # Only this task's completion may reclaim the slot: a stale
        # callback from a predecessor must not evict the live replacement.
        if holder and _tasks.get(job_id) is t:
            _tasks.pop(job_id, None)

    task = asyncio.create_task(_track_then_run(holder, factory))
    holder.append(task)
    _tasks[job_id] = task
    task.add_done_callback(release)
    return task


async def _track_then_run(
    holder: list[asyncio.Task],
    factory: Callable[[], Awaitable[object]],
) -> object:
    """Yield once so the spawn site registers the task before any user code.

    Registration precedes the first ``await`` of ``factory``, so an early
    failure can never land in a task the registry never saw.
    """
    await asyncio.sleep(0)
    return await factory()


def cancel_job_task(job_id: str) -> None:
    """Cancel a running job task (delete path); state row untouched."""
    task = _tasks.get(job_id)
    if task is not None and not task.done():
        task.cancel()
