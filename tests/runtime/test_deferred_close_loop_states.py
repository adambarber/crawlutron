"""DeferredClose reset partitions by loop state and bounds abandoned closes (#2414)."""

from __future__ import annotations

import asyncio
import gc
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
    close_loop_with_events,
    run_under_running_loop,
    start_on_idle_loop,
)
from tests._timing_harnesses import HANG_GUARD_SECONDS, await_until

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
    """Run a failed close to done, then stop the loop before its done callback."""
    loop = asyncio.new_event_loop()

    def _start() -> None:
        owner.schedule(resource)
        loop.call_soon(loop.stop)

    loop.call_soon(_start)
    loop.run_forever()
    reset()
    loop.close()


def _logged_failures(caplog) -> list[object]:
    """The error field of every deferred close failure record the run logged."""
    return [
        getattr(record, "error", None)
        for record in caplog.records
        if record.getMessage() == "deferred_close_failed"
    ]


def _settle_loop(
    loop: asyncio.AbstractEventLoop, owner: _PendingOwner, *, guard: float = HANG_GUARD_SECONDS
) -> None:
    """Drive an idle loop until the owner has forgotten its settled tasks."""

    async def _settle() -> None:
        await await_until(
            lambda: owner.pending_count == 0, "the owner to forget its settled closes", guard=guard
        )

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


@pytest.mark.parametrize("method", ["cancel_and_settle", "cancel_pending"])
def test_cancel_and_settle_releases_a_closed_loop_and_records_the_decline(method) -> None:
    """A closed loop is never cancelled or driven; ownership is released and recorded."""
    clear_declined_closes()
    owner, resource, loop = _idle_wedged()
    events = close_loop_with_events(loop)
    try:
        getattr(owner, method)()
        assert owner.pending_count == 0
        assert resource.cancelled is False
        assert declined_closes().get(("loop_closed", "WedgedClose")) == 1
        del resource
        gc.collect()
        assert events == [], f"the closed loop reported task destruction: {events!r}"
        assert "Task was destroyed" not in repr(events)
    finally:
        clear_declined_closes()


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
        assert resource.task is not None
        assert resource.task.cancelling() == 0
        cancelled_before_release = resource.cancelled
        assert cancelled_before_release is False
    finally:
        loop.call_soon_threadsafe(owner.cancel_pending)
        asyncio.run_coroutine_threadsafe(_await_forgotten(owner), loop).result(
            timeout=HANG_GUARD_SECONDS + 1.0
        )
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()
    cancelled_after_release = resource.cancelled
    assert cancelled_after_release is True
    assert owner.pending_count == 0


async def _await_forgotten(owner: _PendingOwner, *, guard: float = HANG_GUARD_SECONDS) -> None:
    """Yield on a running loop until the owner has no pending close."""
    await await_until(lambda: owner.pending_count == 0, "the owner to forget its pending closes", guard=guard)


@pytest.mark.parametrize("method", ["cancel_and_settle", "cancel_pending"])
def test_done_failed_task_is_logged_not_dropped(caplog, method) -> None:
    """A finished failure whose done callback cannot run is retrieved, logged and forgotten."""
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
    """A cancellation-ignoring close receives the reissued bounded cancel and settles."""
    owner: DeferredClose[StubbornClose] = DeferredClose(aclose=StubbornClose.aclose, drain_budget_seconds=0.0)
    resource = StubbornClose(max_cancels=1)
    loop = start_on_idle_loop(lambda: owner.schedule(resource), resource)
    try:
        owner.cancel_and_settle()
        assert resource.finished is False
        assert owner.pending_count == 0
        assert resource.cancellations == 2, "the bounded settle round did not reissue cancellation"
    finally:
        resource.release.set()
        _settle_loop(loop, owner)
        loop.close()
    assert resource.task is not None and resource.task.cancelled()


async def test_bounded_owner_abandons_settling_closes_past_the_ceiling() -> None:
    """Cancellation-ignoring closes stay bounded and abandonment is recorded."""
    resources = [StubbornClose(max_cancels=1) for _ in range(4)]
    evicted: list[StubbornClose] = []
    abandoned: list[StubbornClose] = []
    owner: DeferredClose[StubbornClose] = DeferredClose(
        aclose=StubbornClose.aclose,
        max_pending=2,
        on_evict=evicted.append,
        on_abandon=abandoned.append,
    )
    scheduled: list[StubbornClose] = []
    try:
        for resource in resources[:2]:
            owner.schedule(resource)
            scheduled.append(resource)
        await await_until(
            lambda: all(resource.started.is_set() for resource in resources[:2]), "the first closes to start"
        )
        for resource in resources[2:]:
            owner.schedule(resource)
            scheduled.append(resource)
        assert owner.pending_count == 2
        assert evicted == resources[:2]
        assert abandoned == resources[:2]
    finally:
        for resource in scheduled:
            resource.release.set()
        await await_until(
            lambda: all(resource.finished for resource in scheduled),
            "the scheduled stubborn closes to finish",
        )
        await await_until(lambda: owner.pending_count == 0, "the owned closes to be forgotten")


async def test_stubborn_close_cancellation_ignore_is_bounded() -> None:
    """Mutant: an unbounded stubborn double hangs teardown after it stops releasing."""
    owner: DeferredClose[StubbornClose] = DeferredClose(aclose=StubbornClose.aclose)
    resource = StubbornClose(max_cancels=1)
    owner.schedule(resource)
    try:
        await await_until(lambda: resource.started.is_set(), "the stubborn close to start")
        owner.cancel_pending()
        await await_until(lambda: resource.cancellations == 1, "the first cancel to be ignored")
        assert owner.pending_count == 1
        owner.cancel_pending()
        await await_until(lambda: owner.pending_count == 0, "the bounded stubborn close to cancel")
    finally:
        resource.release.set()
        await await_until(lambda: owner.pending_count == 0, "the bounded stubborn close to settle")
    assert resource.task is not None and resource.task.cancelled()
    assert resource.cancellations == 2


def test_failing_assertion_in_a_stubborn_close_test_exits_without_teardown_hang() -> None:
    """A failing assertion releases stubborn closes in finally, so Runner teardown returns."""

    async def _failing_case() -> None:
        owner: DeferredClose[StubbornClose] = DeferredClose(aclose=StubbornClose.aclose)
        resource = StubbornClose()
        try:
            owner.schedule(resource)
            await await_until(lambda: resource.started.is_set(), "the stubborn close to start")
            raise AssertionError("simulated failing assertion")
        finally:
            resource.release.set()
            await await_until(lambda: resource.finished, "the stubborn close to finish in finally")
            await await_until(lambda: owner.pending_count == 0, "the owner to forget in finally")

    with asyncio.Runner() as runner:
        with pytest.raises(AssertionError, match="simulated failing assertion"):
            runner.run(_failing_case())


def test_max_pending_rejects_zero_or_negative_values() -> None:
    """Mutant: max_pending=0 slips past construction and raises StopIteration on schedule."""
    for bad in (0, -1):
        with pytest.raises(ValueError, match="None or >= 1"):
            DeferredClose(aclose=StubbornClose.aclose, max_pending=bad)


async def test_raising_eviction_callback_keeps_bookkeeping_complete() -> None:
    """Mutant: running on_evict before moving the close loses it when the callback raises."""

    def _raise(_resource: WedgedClose) -> None:
        raise RuntimeError("evict boom")

    owner: DeferredClose[WedgedClose] = DeferredClose(
        aclose=WedgedClose.aclose, max_pending=1, on_evict=_raise
    )
    first = WedgedClose()
    replacement = WedgedClose()
    owner.schedule(first)
    await await_until(lambda: first.started.is_set(), "the first close to start")
    try:
        with pytest.raises(RuntimeError, match="evict boom"):
            owner.schedule(replacement)
        assert owner.pending_count == 1
        assert replacement.started.is_set() is False
        await await_until(lambda: first.cancelled, "the evicted close to cancel")
        await await_until(lambda: owner.pending_count == 0, "the evicted close to settle")
    finally:
        first.release.set()
        replacement.release.set()


async def test_raising_abandon_callback_keeps_bookkeeping_complete() -> None:
    """Mutant: running on_abandon before deleting the entry leaves it owned;
    an aborted schedule also skips the stable-zero empty notice.
    """

    def _raise(_resource: StubbornClose) -> None:
        raise RuntimeError("abandon boom")

    emptied: list[int] = []
    owner: DeferredClose[StubbornClose] = DeferredClose(
        aclose=StubbornClose.aclose,
        max_pending=1,
        on_abandon=_raise,
        on_empty=lambda current: emptied.append(current.pending_count),
    )
    first = StubbornClose(max_cancels=1)
    replacement = StubbornClose()
    owner.schedule(first)
    try:
        await await_until(lambda: first.started.is_set(), "the first close to start")
        with pytest.raises(RuntimeError, match="abandon boom"):
            owner.schedule(replacement)
        assert owner.pending_count == 0
        assert replacement.started.is_set() is False
        assert emptied == [0], f"an aborted schedule skipped its stable-zero empty notice: {emptied}"
    finally:
        first.release.set()
        replacement.release.set()
        await await_until(lambda: first.finished, "the abandoned stubborn close to finish")


async def test_on_empty_is_not_notified_during_a_replacement_schedule() -> None:
    """Mutant: on_empty fires inside _make_room before the replacement task is owned."""
    empty_calls: list[int] = []
    owner: DeferredClose[StubbornClose] = DeferredClose(
        aclose=StubbornClose.aclose,
        max_pending=1,
        on_empty=lambda current: empty_calls.append(current.pending_count),
    )
    first = StubbornClose(max_cancels=1)
    replacement = StubbornClose(max_cancels=1)
    try:
        owner.schedule(first)
        await await_until(lambda: first.started.is_set(), "the first close to start")
        owner.schedule(replacement)
        assert empty_calls == [], f"on_empty fired while scheduling replacement: {empty_calls}"
        assert owner.pending_count == 1
        await await_until(lambda: replacement.started.is_set(), "the replacement close to start")
        replacement.release.set()
        await await_until(lambda: owner.pending_count == 0, "the replacement close to settle")
        assert empty_calls == [0], f"on_empty did not fire once at stable zero: {empty_calls}"
    finally:
        first.release.set()
        replacement.release.set()
        await await_until(lambda: owner.pending_count == 0, "the deferred closes to settle")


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


def _drive_closed_loop_replacement[T: WedgedClose](
    owner: DeferredClose[T],
    destroyed: list[T],
    holder: list[T],
    replacement: T,
    events: list[dict[str, object]],
) -> None:
    """Schedule a replacement on a live loop and prove the dead-loop task is retired."""
    drive_loop = asyncio.new_event_loop()

    async def _drive() -> None:
        owner.schedule(replacement)
        assert owner.pending_count == 1
        assert destroyed == holder
        assert declined_closes().get(("loop_closed", type(replacement).__name__)) == 1
        destroyed.clear()
        holder.clear()
        gc.collect()
        assert events == [], f"the closed loop reported task destruction: {events!r}"
        replacement.release.set()
        await await_until(lambda: owner.pending_count == 0, "the replacement close to finish")

    try:
        drive_loop.run_until_complete(_drive())
    finally:
        replacement.release.set()
        if not drive_loop.is_closed():
            drive_loop.close()
        clear_declined_closes()


def test_closed_loop_eviction_retires_the_displaced_task_without_events() -> None:
    """Mutant: dropping a closed-loop pending close without retirement destroys it."""
    clear_declined_closes()
    evicted: list[WedgedClose] = []
    owner: DeferredClose[WedgedClose] = DeferredClose(
        aclose=WedgedClose.aclose, max_pending=1, on_evict=evicted.append
    )
    holder = [WedgedClose()]
    loop = start_on_idle_loop(lambda: owner.schedule(holder[0]), holder[0])
    events = close_loop_with_events(loop)
    _drive_closed_loop_replacement(owner, evicted, holder, WedgedClose(), events)


def test_closed_loop_abandon_retires_the_settling_task_without_events() -> None:
    """Mutant: removing retirement from abandon destroys a closed-loop settling task."""
    clear_declined_closes()
    abandoned: list[StubbornClose] = []
    owner: DeferredClose[StubbornClose] = DeferredClose(
        aclose=StubbornClose.aclose, max_pending=1, on_abandon=abandoned.append
    )
    holder = [StubbornClose(max_cancels=1)]
    loop = start_on_idle_loop(lambda: owner.schedule(holder[0]), holder[0])
    owner.cancel_pending()
    events = close_loop_with_events(loop)
    _drive_closed_loop_replacement(owner, abandoned, holder, StubbornClose(max_cancels=1), events)


class _StuckOwner:
    """An owner whose done callback was dropped: pending_count never clears."""

    @property
    def pending_count(self) -> int:
        return 1


def test_start_on_idle_loop_raises_fast_when_schedule_stalls() -> None:
    """Mutant: a stalled schedule must fail bounded, not hang the harness."""
    resource = WedgedClose()
    with pytest.raises(AssertionError, match="never became true"):
        start_on_idle_loop(lambda: None, resource, guard=0.05)


def test_settle_loop_raises_fast_when_a_done_callback_is_dropped() -> None:
    """Mutant: a dropped done callback must fail bounded, not hang teardown."""
    loop = asyncio.new_event_loop()
    try:
        with pytest.raises(AssertionError, match="never became true"):
            _settle_loop(loop, _StuckOwner(), guard=0.05)
    finally:
        loop.close()


async def test_await_forgotten_raises_fast_when_a_done_callback_is_dropped() -> None:
    """Mutant: the cross-thread join must fail bounded when pending_count stays set."""
    with pytest.raises(AssertionError, match="never became true"):
        await _await_forgotten(_StuckOwner(), guard=0.05)
