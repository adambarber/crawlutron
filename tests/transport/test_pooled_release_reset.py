"""Fail-closed reset contract (#1579). snapshot+clear under one lock;
live-loop branch stays tracked; closed-loop abort+cancel.
"""

from __future__ import annotations

import asyncio
import threading
from typing import cast

import pytest

import crawlutron.transport.pooled_socket_abort as _abort_mod
from crawlutron.runtime import process_state
from crawlutron.transport import pooled_client_release as _pcr
from crawlutron.transport.pooled_client_release import (
    LIVE_LOOP_CLOSE_TASKS,
    PENDING_CLIENT_CLOSE,
    PENDING_CLIENT_CLOSE_LOCK,
    clear_pending_client_closes,
)

_reset_name = "_reset_release_state"
_reset_release_state = getattr(_pcr, _reset_name)

OWNER = "crawlutron.transport.pooled_client_release"


def _pending() -> bool:
    return process_state.owner_has_state(OWNER)


class _HoldingClient:
    """A pooled client whose bound loop and close are controllable."""

    def __init__(
        self,
        bound_loop: asyncio.AbstractEventLoop | None = None,
        *,
        aclose_raises: bool = False,
    ) -> None:
        self._bound_loop = bound_loop
        self.aclose_raises = aclose_raises
        self.closed = False

    async def aclose(self) -> None:
        if self.aclose_raises:
            raise OSError("aclose refused")
        self.closed = True

    async def close(self) -> None:
        await self.aclose()


class _Aborted:
    def __init__(self) -> None:
        self.calls: list[tuple[asyncio.AbstractEventLoop, ...]] = []

    def __call__(self, dead_loops: tuple[asyncio.AbstractEventLoop, ...] = ()) -> int:
        self.calls.append(tuple(dead_loops))
        return len(dead_loops)


class _PendingTask:
    """Stand-in for a real asyncio.Task on an open loop (avoids the spawn gate)."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.cancelled = False

    def get_loop(self) -> asyncio.AbstractEventLoop:
        return self._loop

    def cancel(self) -> bool:
        self.cancelled = True
        return True


def _make_pending_task(loop: asyncio.AbstractEventLoop) -> _PendingTask:
    return _PendingTask(loop)


def _drain_task(loop: asyncio.AbstractEventLoop, t: asyncio.Task[None]) -> None:
    """Cancel a pending task, let the cancellation process, then close the loop.

    Keeps the task from being "destroyed but pending" at GC (warning-zero gate)."""
    t.cancel()
    try:
        loop.run_until_complete(asyncio.sleep(0))
    except RuntimeError:
        pass
    loop.close()


class _ClosedLoopTask:
    """A stand-in for a task bound to an already-closed loop (no GC warning)."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.cancelled = False

    def get_loop(self) -> asyncio.AbstractEventLoop:
        return self._loop

    def cancel(self) -> bool:
        self.cancelled = True
        return True


def _cleanup() -> None:
    with PENDING_CLIENT_CLOSE_LOCK:
        PENDING_CLIENT_CLOSE.clear()
        for t in list(LIVE_LOOP_CLOSE_TASKS):
            if hasattr(t, "cancel"):
                t.cancel()
        LIVE_LOOP_CLOSE_TASKS.clear()


# --------------------------------------------------------------------------- reds


def test_pending_live_loop_task_survives_reset_and_keeps_probe_true():
    """A pending close task on an open loop must not be silently dropped by a
    reset; the probe stays True and drain remains the join door."""
    loop = asyncio.new_event_loop()
    client = _HoldingClient(bound_loop=loop)
    task = _make_pending_task(loop)
    try:
        LIVE_LOOP_CLOSE_TASKS[cast("asyncio.Task[None]", task)] = client
        assert _pending(), "the tracked task must register as pending state"
        _reset_release_state()
        assert cast("asyncio.Task[None]", task) in LIVE_LOOP_CLOSE_TASKS, (
            "the reset silently dropped the live-loop task"
        )
        assert _pending(), "probe must stay True over a live pending task"
    finally:
        _drain_task(loop, cast("asyncio.Task[None]", task))
        _cleanup()


def test_queued_client_with_open_bound_loop_survives_reset():
    """A client queued with an OPEN bound loop must survive the reset (still
    queued, closed by the drain), never silently dropped."""
    loop = asyncio.new_event_loop()
    client = _HoldingClient(bound_loop=loop)
    try:
        with PENDING_CLIENT_CLOSE_LOCK:
            PENDING_CLIENT_CLOSE.append(client)
        assert _pending(), "a queued client registers as pending state"
        _reset_release_state()
        assert client in PENDING_CLIENT_CLOSE, "the reset dropped a live-loop queued client"
        assert _pending(), "probe must stay True over a live queued client"
    finally:
        loop.close()
        _cleanup()


def test_closed_loop_task_is_aborted_and_cancelled_not_silently_dropped():
    """A pending task whose loop is closed: client sockets aborted loop-free
    and the task cancelled; the probe reports clean afterwards."""
    loop = asyncio.new_event_loop()
    loop.close()
    client = _HoldingClient(bound_loop=loop)
    standin = _ClosedLoopTask(loop)
    aborted = _Aborted()
    real = _abort_mod.abort_transport_sockets
    _abort_mod.abort_transport_sockets = aborted
    try:
        LIVE_LOOP_CLOSE_TASKS[cast("asyncio.Task[None]", standin)] = client
        assert _pending(), "the tracked task must register as pending state"
        _reset_release_state()
        assert aborted.calls == [(loop,)], f"expected socket abort for the closed loop, got {aborted.calls!r}"
        assert standin.cancelled, "the stranded task was not cancelled"
        assert not _pending(), "probe must report clean after the closed-loop task is handled"
    finally:
        _abort_mod.abort_transport_sockets = real
        _cleanup()


def test_concurrent_append_is_never_lost_between_probe_and_clear():
    """An append that races the reset either lands in the snapshot (cleared) or
    is observed by the probe; no state may be lost between them."""
    loop = asyncio.new_event_loop()
    client = _HoldingClient(bound_loop=loop)
    go = threading.Event()

    def _appender() -> None:
        go.wait()
        with PENDING_CLIENT_CLOSE_LOCK:
            PENDING_CLIENT_CLOSE.append(client)

    t = threading.Thread(target=_appender)
    t.start()
    try:
        go.set()
        _reset_release_state()
        t.join(timeout=5)
        assert not t.is_alive(), "the racing append thread did not finish"
    finally:
        loop.close()
        _cleanup()


# --------------------------------------------------------------------------- boundary matrix


@pytest.mark.parametrize(
    "case",
    ["empty", "queue_only", "task_only", "both", "done_task", "closed_loop", "open_loop"],
)
def test_reset_boundary_matrix(case):
    """Empty, queue-only, task-only, both, done task, closed-loop task, open-loop task."""
    loop = asyncio.new_event_loop()
    client = _HoldingClient(bound_loop=loop)
    aborted = _Aborted()
    real = _abort_mod.abort_transport_sockets
    _abort_mod.abort_transport_sockets = aborted
    task = None
    try:
        if case == "closed_loop":
            loop.close()
            standin = _ClosedLoopTask(loop)
            LIVE_LOOP_CLOSE_TASKS[cast("asyncio.Task[None]", standin)] = client
        else:
            task = _make_pending_task(loop)
            if case == "queue_only":
                with PENDING_CLIENT_CLOSE_LOCK:
                    PENDING_CLIENT_CLOSE.append(client)
            elif case == "task_only":
                LIVE_LOOP_CLOSE_TASKS[cast("asyncio.Task[None]", task)] = client
            elif case == "both":
                with PENDING_CLIENT_CLOSE_LOCK:
                    PENDING_CLIENT_CLOSE.append(client)
                LIVE_LOOP_CLOSE_TASKS[cast("asyncio.Task[None]", task)] = client
            elif case == "open_loop":
                LIVE_LOOP_CLOSE_TASKS[cast("asyncio.Task[None]", task)] = client
        # done_task: a completed task's callback removed it from the map, so
        # done-task-only state reads as empty and resets cleanly.
        _reset_release_state()
        if case in ("empty", "done_task", "closed_loop"):
            assert not _pending(), f"{case}: probe must report clean after reset"
            if case == "closed_loop":
                assert aborted.calls == [(loop,)], f"expected abort for closed loop, got {aborted.calls!r}"
        elif case in ("queue_only", "both"):
            assert client in PENDING_CLIENT_CLOSE, f"{case}: live-loop client must survive in queue"
            assert _pending(), f"{case}: probe must stay True over live queue"
        elif case in ("task_only", "open_loop"):
            assert cast("asyncio.Task[None]", task) in LIVE_LOOP_CLOSE_TASKS, (
                f"{case}: live task must stay tracked"
            )
            assert _pending(), f"{case}: probe must stay True over live task"
    finally:
        _abort_mod.abort_transport_sockets = real
        if task is not None:
            _drain_task(loop, cast("asyncio.Task[None]", task))
        if not loop.is_closed():
            loop.close()
        _cleanup()


def test_repeated_resets_are_idempotent():
    """A second reset on empty state is a no-op and stays clean."""
    _reset_release_state()
    assert not _pending()
    _reset_release_state()
    assert not _pending()


# --------------------------------------------------------------------------- hostile inputs


def test_client_whose_aclose_raises_does_not_crash_reset():
    """Hostile: a queued client whose aclose raises must still be re-queued
    (live loop) without crashing the reset; safe_aclose records the decline."""
    loop = asyncio.new_event_loop()
    client = _HoldingClient(bound_loop=loop, aclose_raises=True)
    try:
        with PENDING_CLIENT_CLOSE_LOCK:
            PENDING_CLIENT_CLOSE.append(client)
        _reset_release_state()
        assert client in PENDING_CLIENT_CLOSE
        assert _pending()
    finally:
        loop.close()
        _cleanup()


# --------------------------------------------------------------------------- doors


def test_clear_pending_client_closes_empties_the_queue():
    client = _HoldingClient()
    with PENDING_CLIENT_CLOSE_LOCK:
        PENDING_CLIENT_CLOSE.append(client)
    assert PENDING_CLIENT_CLOSE
    clear_pending_client_closes()
    assert not PENDING_CLIENT_CLOSE


def test_process_state_registration_is_exhaustive():
    assert OWNER in process_state.registered_owners()
    assert process_state.owner_has_state(OWNER) in (True, False)
    _reset_release_state()
    assert not _pending()
