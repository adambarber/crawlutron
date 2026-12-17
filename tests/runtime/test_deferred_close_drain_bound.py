"""The drain bound: a wedged aclose trips the budget, never hangs shutdown."""

import asyncio
import logging

from crawlutron.runtime.resource_lifecycle import DeferredClose
from crawlutron_admit import Count, Duration, Grace, NamedRegistry, TaskScope
from tests._clocks import stalled_loop_clock

_LOGGER_NAME = "crawlutron.runtime.resource_lifecycle"
_TIMEOUT_EVENT = "deferred_close_drain_timed_out"


class _Wedged:
    """A resource whose aclose never returns: the shutdown hang shape."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.done = False
        self._gate = asyncio.Event()

    async def aclose(self) -> None:
        self.started.set()
        await self._gate.wait()
        self.done = True


class _Raising:
    """A resource whose aclose raises: the owner path logs it, drain continues."""

    def __init__(self) -> None:
        self.close_calls = 0

    async def aclose(self) -> None:
        self.close_calls += 1
        raise RuntimeError("boom")


class _FatalError(BaseException):
    """A BaseException escaping aclose: only drain's retrieval can log it."""


class _FatalClose:
    """A resource whose aclose raises a BaseException, not an Exception."""

    async def aclose(self) -> None:
        raise _FatalError("fatal close")


class _Cancellable:
    """A close that records the cancellation and completes its cleanup finally."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cleanup = False
        self.task: asyncio.Task[None] | None = None
        self._gate = asyncio.Event()

    def release(self) -> None:
        self._gate.set()

    async def aclose(self) -> None:
        self.task = asyncio.current_task()
        self.started.set()
        try:
            await self._gate.wait()
        finally:
            self.cleanup = True


def _tiny_owner(resource: _Wedged) -> DeferredClose[_Wedged]:
    """An owner whose drain budget is a few milliseconds, so tests trip it fast."""
    owner: DeferredClose[_Wedged] = DeferredClose(aclose=_Wedged.aclose, drain_budget_seconds=0.05)
    owner.schedule(resource)
    return owner


def _tiny_raising_owner() -> tuple[_Raising, DeferredClose[_Raising]]:
    """A tiny-budget owner over one raising close: the joined-raise setup."""
    raiser = _Raising()
    owner: DeferredClose[_Raising] = DeferredClose(aclose=_Raising.aclose, drain_budget_seconds=0.05)
    owner.schedule(raiser)
    return raiser, owner


async def _await_bounded_drain(caplog, owner):
    """Await one bounded drain under WARNING capture, so tests read its log."""
    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        return await asyncio.wait_for(owner.drain(), timeout=2.0)


def _drain_timeout_records(caplog):
    """Every drain-timeout record a run emitted, so tests assert on the bound."""
    return [r for r in caplog.records if r.getMessage() == _TIMEOUT_EVENT]


def _drain_scope() -> TaskScope:
    """The lifecycle door: a lease-free scope for the drain task under test."""
    return TaskScope.process(
        registry=NamedRegistry(name="deferred-drain", limit=Count(1), retry_after=Duration(0.1)),
        grace=Grace(1.0),
    )


async def test_drain_returns_when_a_close_wedges(caplog):
    """A wedged aclose must trip the bound -- drain returns, it never hangs."""
    wedged = _Wedged()
    owner = _tiny_owner(wedged)
    await wedged.started.wait()

    await _await_bounded_drain(caplog, owner)

    assert not wedged.done, "the wedged close must be abandoned, not completed"
    timed_out = _drain_timeout_records(caplog)
    assert timed_out, "the drain timeout was not logged"
    assert timed_out[-1].pending == 1, "the log must name the pending count"


async def test_drain_bounds_many_wedged_closes_once(caplog):
    """N wedged closes share one round: the bound fires once, all are logged."""
    wedged = [_Wedged() for _ in range(3)]
    owner: DeferredClose[_Wedged] = DeferredClose(aclose=_Wedged.aclose, drain_budget_seconds=0.05)
    for one in wedged:
        owner.schedule(one)

    await _await_bounded_drain(caplog, owner)
    timed_out = _drain_timeout_records(caplog)

    assert len(timed_out) == 1, "the bound must fire once for the whole round"
    assert timed_out[0].pending == 3, "the log must name all pending closes"
    assert all(not one.done for one in wedged), "a wedged close must be abandoned"


async def test_drain_stays_joined_on_a_close_that_raises(caplog):
    """A close that raises (not hangs) is caught by the owner: no timeout."""
    raiser, owner = _tiny_raising_owner()

    await _await_bounded_drain(caplog, owner)

    assert raiser.close_calls == 1, "a raising close must still run to completion"
    assert not _drain_timeout_records(caplog), "a raising close must not trip the timeout"
    assert [r for r in caplog.records if r.getMessage() == "deferred_close_failed"], (
        "the raising close's loss must be logged by its owner"
    )


async def test_drain_does_not_time_out_a_raising_close_under_a_loop_stall(caplog, monkeypatch):
    """A finished raising close must not be relabelled a drain timeout by a
    stalled loop. Mutant: revert drain to wait_for(gather(...)) -> this row reds (#2361)."""
    raiser, owner = _tiny_raising_owner()
    stalled_loop_clock(monkeypatch, jump=1.0, arm_below=0.1)

    await _await_bounded_drain(caplog, owner)

    assert raiser.close_calls == 1, "a raising close must still run to completion"
    assert not _drain_timeout_records(caplog), "a finished close must not trip the drain timeout"
    assert [r for r in caplog.records if r.getMessage() == "deferred_close_failed"], (
        "the raising close's loss must be logged by its owner"
    )


async def test_concurrent_drains_each_respect_the_bound():
    """Two drains on one owner are each bounded: neither hangs shutdown."""
    wedged = _Wedged()
    owner = _tiny_owner(wedged)
    await wedged.started.wait()

    results = await asyncio.wait_for(asyncio.gather(owner.drain(), owner.drain()), timeout=2.0)

    assert len(results) == 2 and all(result is None for result in results), "both drains must return"


async def test_cancelling_drain_cancels_pending_closes_and_settles_cleanup():
    """Cancelling a drain must cancel its pending close tasks and settle them
    bounded. Mutant: drop the cancel loop -> this row reds (#2361)."""
    resource = _Cancellable()
    owner: DeferredClose[_Cancellable] = DeferredClose(aclose=_Cancellable.aclose, drain_budget_seconds=0.05)
    owner.schedule(resource)
    async with _drain_scope() as scope:
        handle = scope.spawn_now(owner.drain)
        await resource.started.wait()
    cleanup = resource.cleanup
    close_cancelled = resource.task is not None and resource.task.cancelled()
    if resource.task is not None and not resource.task.done():
        resource.release()
        await resource.task

    assert handle.task.cancelled(), "the cancelled drain must propagate CancelledError"
    assert cleanup, "the close must observe cancellation and finish its cleanup"
    assert close_cancelled, "the close task must be cancelled and cleared when drain is cancelled"


async def test_drain_retrieves_a_base_exception_close_outcome(caplog):
    """A close ending in a BaseException must have its task outcome retrieved
    and logged with the existing failure contract, never left unretrieved (#2361)."""
    owner: DeferredClose[_FatalClose] = DeferredClose(aclose=_FatalClose.aclose, drain_budget_seconds=0.05)
    loop_errors: list[dict[str, object]] = []
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: loop_errors.append(context))
    try:
        owner.schedule(_FatalClose())
        await _await_bounded_drain(caplog, owner)
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous_handler)
    failed = [r for r in caplog.records if r.getMessage() == "deferred_close_failed"]
    assert [r.error for r in failed] == ["fatal close"], (
        "an escaped BaseException close must be retrieved and logged by its owner"
    )
    assert not loop_errors, f"the loop reported unretrieved task errors: {loop_errors}"
