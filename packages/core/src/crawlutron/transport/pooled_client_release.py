"""Releasing pooled clients across loop boundaries.

``discard_if_unowned_loop`` decides where a superseded client's close runs:
owning loop, fresh loop, background thread, or a tracked task on the owner.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable, Coroutine
from typing import Protocol, cast

from crawlutron.runtime import process_state

__all__ = [
    "PooledClient",
    "PENDING_CLIENT_CLOSE",
    "PENDING_CLIENT_CLOSE_LOCK",
    "LIVE_LOOP_CLOSE_TASKS",
    "clear_pending_client_closes",
    "close_on_fresh_loop",
    "close_on_thread",
    "discard_if_unowned_loop",
    "drain_pending_client_closes",
    "bound_loop_of",
    "safe_aclose",
]


class PooledClient(Protocol):
    """What every pooled kind answers to: close handles and the loop binding the
    pool installs. httpx closes through ``aclose``; curl_cffi through ``close``.
    """

    def close(self) -> object: ...
    async def aclose(self) -> object: ...


# Superseded loop-bound pooled clients awaiting a loop to close on: the one
# shared backlog across every release helper, public for the reset doors below.
PENDING_CLIENT_CLOSE: list[PooledClient] = []
PENDING_CLIENT_CLOSE_LOCK = threading.Lock()

# Tracked close tasks on the owning loop; the teardown drains them before
# the loop closes, and a reset aborts each client's sockets loop-free.
LIVE_LOOP_CLOSE_TASKS: dict[asyncio.Task[None], PooledClient] = {}

# Hooks invoked at the reset's clear→update window, after the map is cleared
# and before live tasks are re-added; hooks run outside the lock.
_RESET_HOOK: list[Callable[[], None]] = []


async def safe_aclose(client: PooledClient) -> None:
    """Await a pooled client's async close, recording any failure in the #643
    decline record -- the client is being replaced, so a close error is non-fatal.
    """
    from crawlutron.runtime.resource_lifecycle import record_declined_close

    try:
        # curl_cffi's AsyncSession closes through ``close()`` (a coroutine),
        # httpx through ``aclose()``; either handle satisfies the await here.
        close = client.aclose if hasattr(client, "aclose") else client.close
        await cast(Awaitable[object], close())
    except Exception:
        record_declined_close("aclose_failed", type(client).__name__)


def close_on_fresh_loop(close: Callable[[], Awaitable[object]]) -> None:
    """Close on a fresh loop that owns its teardown.

    Never consults the deprecated get_event_loop; closes the loop and clears
    the thread's current loop so a closed loop is never left current."""
    fresh_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(fresh_loop)
    try:
        fresh_loop.run_until_complete(close())
    finally:
        fresh_loop.close()
        asyncio.set_event_loop(None)


def close_on_thread(close: Callable[[], Awaitable[object]]) -> None:
    """Close on a daemon thread's fresh loop when another loop runs here.

    BaseException is captured and re-raised to the caller; a wait that never
    wakes within 30s raises TimeoutError instead of returning silently."""
    exc: list[BaseException | None] = [None]
    done = threading.Event()

    def _run() -> None:
        try:
            close_on_fresh_loop(close)
        except BaseException as e:  # surface close failures to the caller
            exc[0] = e
        finally:
            done.set()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    if not done.wait(timeout=30):
        raise TimeoutError("close on background thread did not complete within 30s")
    if exc[0] is not None:
        raise exc[0]


def bound_loop_of(client: object) -> asyncio.AbstractEventLoop | None:
    """The loop a pooled client was built on, or None if never bound.

    The one reader of ``_bound_loop`` (``bind_to_running_loop`` writes it), so the seam
    stays a pair: tolerate foreign objects yet answer the loop identity comparisons need.
    """
    return getattr(client, "_bound_loop", None)


def _close_captured_and_queue(client: PooledClient) -> Coroutine[object, object, None]:
    """Close the captured client, then empty the pending queue.

    The queue empties inside the same task, or a sync reset later would host
    a fresh loop on a thread whose loop still runs.
    """

    async def _run() -> None:
        await safe_aclose(client)
        while True:
            with PENDING_CLIENT_CLOSE_LOCK:
                if not PENDING_CLIENT_CLOSE:
                    return
                stale = PENDING_CLIENT_CLOSE.pop(0)
            await safe_aclose(stale)

    return _run()


def _schedule_on_owning_loop(bound: asyncio.AbstractEventLoop, client: PooledClient) -> None:
    """Schedule the captured client's close on the loop the caller runs on.

    Blocking would deadlock that loop (stranding the socket for GC), so the
    close is a tracked task the teardown drains before the loop closes."""
    task: asyncio.Task[None] = bound.create_task(_close_captured_and_queue(client))
    with PENDING_CLIENT_CLOSE_LOCK:
        LIVE_LOOP_CLOSE_TASKS[task] = client
    task.add_done_callback(_remove_live_loop_close_task)


def _remove_live_loop_close_task(task: asyncio.Task[None]) -> None:
    """Drop a finished close task from the tracking map.

    The done callback only removes bookkeeping; it never closes the client."""
    with PENDING_CLIENT_CLOSE_LOCK:
        LIVE_LOOP_CLOSE_TASKS.pop(task, None)


def _close_on_owning_loop(bound: asyncio.AbstractEventLoop, close: Callable[[], Awaitable[object]]) -> None:
    """Close on a bound loop: scheduled-and-awaited when it runs on another
    thread, driven directly when it is open but idle."""
    if bound.is_running():
        coro = cast(Coroutine[object, object, object], close())
        asyncio.run_coroutine_threadsafe(coro, bound).result(timeout=30)
    else:
        bound.run_until_complete(close())


def _abort_sockets_on_current_loop(bound: asyncio.AbstractEventLoop) -> None:
    """Abort a client bound to the loop running a reset, dropping it loop-free.

    The close cannot finish until that loop yields, which a synchronous reset
    never does -- scheduling it would re-arm a tracked task (#880)."""
    from crawlutron.transport.pooled_socket_abort import abort_transport_sockets

    abort_transport_sockets((bound,))


def _close_cross_loop(close: Callable[[], Awaitable[object]]) -> None:
    """Close when the client has no open owning loop.

    A loop may be RUNNING on this thread even with no current loop -- hosting a
    fresh loop there raises, so use a background thread in that case."""
    try:
        running = asyncio.get_running_loop() is not None
    except RuntimeError:
        running = False
    if running:
        close_on_thread(close)
    else:
        close_on_fresh_loop(close)


def discard_if_unowned_loop(
    close: Callable[[], Awaitable[object]],
    slot: str,
    namespace: dict[str, PooledClient | None],
    *,
    reset: bool = False,
) -> None:
    """Release ``slot``'s object, closing on its owning loop when drivable.

    ``namespace`` holds the pooled object; one helper serves every pool module.
    With ``reset``, abort a client bound to the running loop, never schedule."""
    client = namespace[slot]
    if client is None:
        return
    bound = bound_loop_of(client)
    if bound is not None and not bound.is_closed():
        # A real pooled client is loop-bound: close on its loop instead of
        # whichever loop happens to be current at teardown.
        if bound.is_running():
            try:
                mine = asyncio.get_running_loop()
            except RuntimeError:
                mine = None
            if mine is bound:
                if reset:
                    _abort_sockets_on_current_loop(bound)
                else:
                    _schedule_on_owning_loop(bound, client)
            else:
                _close_on_owning_loop(bound, close)
        else:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                bound.run_until_complete(close())
            else:
                # Another loop runs here: driving the idle loop raises before
                # the close coroutine starts, stranding it. Close on a worker.
                close_on_thread(close)
        namespace[slot] = None
        return
    _close_cross_loop(close)
    namespace[slot] = None


async def drain_pending_client_closes() -> None:
    """Close superseded queued clients and join this loop's own close tasks."""
    while True:
        with PENDING_CLIENT_CLOSE_LOCK:
            if not PENDING_CLIENT_CLOSE:
                break
            client = PENDING_CLIENT_CLOSE.pop(0)
        await safe_aclose(client)
    # Join this loop's own close tasks (a reset called from inside the owning
    # loop); the task draining right now is excluded or the gather waits on itself.
    me = asyncio.current_task()
    while pending := {
        task
        for task in LIVE_LOOP_CLOSE_TASKS
        if task is not me and task.get_loop() is asyncio.get_running_loop()
    }:
        await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.sleep(0)


def _clear_live_loop_close_tasks() -> None:
    """Reset door: drop every tracked live-loop close task.

    The tasks are done or cancelled by the time a reset runs; the map itself
    is module state the reset family must be able to empty."""
    with PENDING_CLIENT_CLOSE_LOCK:
        LIVE_LOOP_CLOSE_TASKS.clear()


def _reset_release_state() -> None:
    """Fail-closed reset: snapshot+clear under one lock; live-loop tasks stay
    tracked; closed-loop tasks get sockets aborted and tasks cancelled."""
    from crawlutron.transport.pooled_socket_abort import abort_transport_sockets

    with PENDING_CLIENT_CLOSE_LOCK:
        queued_snapshot = list(PENDING_CLIENT_CLOSE)
        tasks_snapshot = dict(LIVE_LOOP_CLOSE_TASKS)
        PENDING_CLIENT_CLOSE.clear()
        LIVE_LOOP_CLOSE_TASKS.clear()

    closed_loops: list[asyncio.AbstractEventLoop] = []
    live_queued: list[PooledClient] = []
    for client in queued_snapshot:
        bound = bound_loop_of(client)
        if bound is not None and bound.is_closed():
            closed_loops.append(bound)
        else:
            live_queued.append(client)
    if closed_loops:
        abort_transport_sockets(tuple(closed_loops))

    # Handle closed-loop tasks: abort sockets and cancel (outside lock)
    for t, client in tasks_snapshot.items():
        loop = t.get_loop()
        if loop is None or loop.is_closed():
            bound = bound_loop_of(client)
            if bound is not None:
                abort_transport_sockets((bound,))
            if not t.done():
                t.cancel()

    # clear→update window: run hooks while the map is cleared, before re-add.
    for hook in list(_RESET_HOOK):
        hook()

    # Re-add live-loop tasks under lock, checking done at re-add time
    with PENDING_CLIENT_CLOSE_LOCK:
        PENDING_CLIENT_CLOSE.extend(live_queued)
        for t, client in tasks_snapshot.items():
            loop = t.get_loop()
            if loop is not None and not loop.is_closed() and not t.done():
                LIVE_LOOP_CLOSE_TASKS[t] = client


def clear_pending_client_closes() -> None:
    """Reset door: empty the pending-close queue without closing anything.

    The reset family releases the queued clients through the drain first;
    this door exists so tests can isolate the queue state itself."""
    with PENDING_CLIENT_CLOSE_LOCK:
        PENDING_CLIENT_CLOSE.clear()


def _has_pending_client_state() -> bool:
    """Whether the release module still holds queued clients or close tasks.

    Reads the queue and the task map under one lock so the probe cannot return
    False over populated state between a concurrent append and the clear."""
    with PENDING_CLIENT_CLOSE_LOCK:
        return bool(PENDING_CLIENT_CLOSE) or bool(LIVE_LOOP_CLOSE_TASKS)


# The release module owns its own reset-shaped state (queue + tracked tasks);
# registering it keeps the reset family exhaustive.
process_state.register(__name__, _reset_release_state, _has_pending_client_state)
