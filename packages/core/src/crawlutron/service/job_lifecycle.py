"""Job runner task lifecycle: the task registry and its spawn/cancel/drain seams."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from crawlutron.runtime import process_state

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


#: How long a runner gets to observe the shutdown event and persist PAUSED
#: before its task is cancelled.
_SHUTDOWN_GRACE_SECONDS = 5.0


async def shutdown_job_runner(*, grace_seconds: float = _SHUTDOWN_GRACE_SECONDS) -> None:
    """Cancel all running job tasks and await their exit, then drain webhooks.

    Runners first get ``grace_seconds`` to observe the shutdown event and pause
    their row; only what is still running afterwards is cancelled.
    """
    drained = list(_tasks.items())
    if drained:
        await asyncio.wait([task for _job_id, task in drained], timeout=grace_seconds)
        # A runner that finished during the grace has already left the registry;
        # keep its pair so its exception is awaited, and add anything spawned since.
        known = {id(task) for _job_id, task in drained}
        drained += [(job_id, task) for job_id, task in _tasks.items() if id(task) not in known]
        for _job_id, task in drained:
            if not task.done():
                task.cancel()
    for job_id, task in drained:
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.warning("job_runner_shutdown_task_error", extra={"job_id": job_id})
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
