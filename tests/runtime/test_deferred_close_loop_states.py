"""DeferredClose reset partitions by loop state and bounds abandoned closes (#2414)."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Coroutine
from typing import Protocol

import pytest

from crawlutron.runtime import process_state
from crawlutron.runtime.resource_lifecycle import (
    DeferredClose,
    clear_declined_closes,
    declined_closes,
)
from tests._deferred_close_harnesses import (
    ClosingResource,
    StubbornClose,
    WedgedClose,
    run_under_running_loop,
    start_on_idle_loop,
)
from tests._timing_harnesses import await_until

_LOGGER_NAME = "crawlutron.runtime.resource_lifecycle"


class _PendingOwner(Protocol):
    """An owner exposing the public pending_count probe."""

    @property
    def pending_count(self) -> int: ...


class _FatalError(BaseException):
    """A BaseException escaping aclose, requiring owner-side retrieval."""


class _FatalClose(ClosingResource):
    """Raise a BaseException from aclose inside its own task."""

    async def aclose(self) -> None:
        raise _FatalError("fatal close")


def _reset_before_done_callback(owner, resource, reset) -> None:
    """Run a failed close, then reset in the same batch before its done callback."""
    loop = asyncio.new_event_loop()

    def _start() -> None:
        owner.schedule(resource)
        loop.call_soon(_trigger)

    def _trigger() -> None:
        reset()
        loop.call_soon(loop.stop)

    loop.call_soon(_start)
    loop.run_forever()
    loop.close()


def _logged_failures(caplog) -> list[object]:
    """The error field of every deferred close failure record the run logged."""
    return [
        getattr(record, "error", None)
        for record in caplog.records
        if record.getMessage() == "deferred_close_failed"
    ]


def _settle_loop(loop: asyncio.AbstractEventLoop, owner: _PendingOwner) -> None:
    """Drive an idle loop until the owner has forgotten its settled tasks."""

    async def _settle() -> None:
        while owner.pending_count:
            await asyncio.sleep(0)

    loop.run_until_complete(_settle())


def _idle_wedged() -> tuple[DeferredClose[WedgedClose], WedgedClose, asyncio.AbstractEventLoop]:
    """An owner and started wedged close left pending on an idle loop."""
    owner: DeferredClose[WedgedClose] = DeferredClose(aclose=WedgedClose.aclose, drain_budget_seconds=0.05)
    resource = WedgedClose()
    return owner, resource, start_on_idle_loop(lambda: owner.schedule(resource), resource)


def test_schedule_on_a_closed_running_loop_records_the_decline(monkeypatch) -> None:
    """A loop that reports itself closed records loop_closed instead of scheduling a task."""
    clear_declined_closes()
    closed = asyncio.new_event_loop()
    closed.close()
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: closed)
    owner: DeferredClose[ClosingResource] = DeferredClose(aclose=ClosingResource.aclose)
    owner.schedule(ClosingResource(), skip_if_closed=False)
    assert declined_closes().get(("loop_closed", "ClosingResource")) == 1
    assert owner.pending_count == 0
    assert process_state.owner_has_state("crawlutron.runtime.resource_lifecycle") is True
    clear_declined_closes()


def test_cancel_and_settle_drives_an_idle_loop_from_a_sync_caller() -> None:
    """Idle loop with no running loop settles here; the close is cancelled."""
    owner, resource, loop = _idle_wedged()
    try:
        owner.cancel_and_settle()
        assert resource.cancelled is True
        assert owner.pending_count == 0
    finally:
        loop.close()


def test_cancel_and_settle_uses_a_worker_for_an_idle_loop_while_another_runs() -> None:
    """An idle loop cannot be driven on a thread already running another loop."""
    owner, resource, loop = _idle_wedged()
    try:
        run_under_running_loop(owner.cancel_and_settle)
        assert resource.cancelled is True
        assert owner.pending_count == 0
    finally:
        loop.close()


def test_cancel_and_settle_releases_a_closed_loop_and_records_the_decline() -> None:
    """A closed loop is never cancelled or driven; ownership is released and recorded."""
    clear_declined_closes()
    owner, resource, loop = _idle_wedged()
    loop.close()
    owner.cancel_and_settle()
    assert owner.pending_count == 0
    assert resource.cancelled is False
    assert declined_closes().get(("loop_closed", "WedgedClose")) == 1


def test_cancel_and_settle_keeps_a_close_on_another_threads_running_loop_tracked() -> None:
    """A running loop on another thread keeps its close tracked, never cancelled here."""
    owner: DeferredClose[WedgedClose] = DeferredClose(aclose=WedgedClose.aclose, drain_budget_seconds=0.05)
    resource = WedgedClose()
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    loop.call_soon_threadsafe(owner.schedule, resource)
    try:
        assert resource.started.wait(timeout=5), "the close never started on the running loop"
        owner.cancel_and_settle()
        assert owner.pending_count == 1
        cancelled_before_release = resource.cancelled
        assert cancelled_before_release is False
    finally:
        loop.call_soon_threadsafe(owner.cancel_pending)
        asyncio.run_coroutine_threadsafe(_await_forgotten(owner), loop).result(timeout=5)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()
    cancelled_after_release = resource.cancelled
    assert cancelled_after_release is True
    assert owner.pending_count == 0


async def _await_forgotten(owner: _PendingOwner) -> None:
    """Yield on a running loop until the owner has no pending close."""
    while owner.pending_count:
        await asyncio.sleep(0)


@pytest.mark.parametrize("method", ["cancel_and_settle", "cancel_pending"])
def test_done_failed_task_is_logged_not_dropped(caplog, method) -> None:
    """A finished non-cancelled failure still mapped at reset is retrieved and logged."""
    owner: DeferredClose[_FatalClose] = DeferredClose(aclose=_FatalClose.aclose)
    reset = owner.cancel_and_settle if method == "cancel_and_settle" else owner.cancel_pending
    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        _reset_before_done_callback(owner, _FatalClose(), reset)
    assert owner.pending_count == 0
    assert _logged_failures(caplog) == ["fatal close"]


def test_cancel_and_settle_reraises_a_worker_loop_failure(monkeypatch) -> None:
    """A worker loop that refuses to run surfaces the failure and keeps ownership truthful."""
    owner, resource, loop = _idle_wedged()
    original = loop.run_until_complete

    def _failing(awaitable: Coroutine[object, object, None]) -> None:
        awaitable.close()
        raise RuntimeError("worker loop refused")

    monkeypatch.setattr(loop, "run_until_complete", _failing)
    try:
        with pytest.raises(RuntimeError, match="worker loop refused"):
            run_under_running_loop(owner.cancel_and_settle)
        assert owner.pending_count == 1
    finally:
        monkeypatch.setattr(loop, "run_until_complete", original)
        _settle_loop(loop, owner)
        loop.close()
    assert resource.cancelled is True


def test_nested_cancel_settle_reissues_cancel_for_a_stubborn_close() -> None:
    """A cancellation-ignoring close stays owned after the bounded settle round."""
    owner: DeferredClose[StubbornClose] = DeferredClose(aclose=StubbornClose.aclose, drain_budget_seconds=0.0)
    resource = StubbornClose()
    loop = start_on_idle_loop(lambda: owner.schedule(resource), resource)
    try:
        owner.cancel_and_settle()
        assert resource.finished is False
        assert owner.pending_count == 1
        resource.release.set()
        _settle_loop(loop, owner)
    finally:
        loop.close()
    assert resource.finished is True


async def test_bounded_owner_abandons_settling_closes_past_the_ceiling() -> None:
    """Cancellation-ignoring closes stay bounded and abandonment is recorded."""
    resources = [StubbornClose() for _ in range(4)]
    evicted: list[StubbornClose] = []
    abandoned: list[StubbornClose] = []
    owner: DeferredClose[StubbornClose] = DeferredClose(
        aclose=StubbornClose.aclose,
        max_pending=2,
        on_evict=evicted.append,
        on_abandon=abandoned.append,
    )
    for resource in resources[:2]:
        owner.schedule(resource)
    await await_until(
        lambda: all(resource.started.is_set() for resource in resources[:2]), "the first closes to start"
    )
    for resource in resources[2:]:
        owner.schedule(resource)
    assert owner.pending_count == 2
    assert evicted == resources[:2]
    assert abandoned == resources[:2]
    for resource in resources:
        resource.release.set()
    await await_until(lambda: all(resource.finished for resource in resources), "the closes to finish")
    await await_until(lambda: owner.pending_count == 0, "the owned closes to be forgotten")


async def test_make_room_logs_a_done_failure_when_evicting_it(caplog) -> None:
    """A finished failed close displaced by a new schedule is logged, not dropped."""
    owner: DeferredClose[ClosingResource] = DeferredClose(
        aclose=lambda resource: resource.aclose(), max_pending=1
    )
    good = ClosingResource()
    loop = asyncio.get_running_loop()
    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        owner.schedule(_FatalClose())
        loop.call_soon(owner.schedule, good)
        await asyncio.sleep(0)
        await owner.drain()
    assert good.events == ["closed"]
    assert owner.pending_count == 0
    assert _logged_failures(caplog) == ["fatal close"]
