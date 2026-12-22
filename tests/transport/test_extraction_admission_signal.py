"""Extraction admission parks on an edge-triggered wake signal, never on polling."""

from __future__ import annotations

import asyncio
import gc
import types
from collections.abc import Callable

import pytest

from crawlutron.transport import extraction_offload as offload_mod
from crawlutron.transport.extraction_gate import ExtractionGate
from crawlutron.transport.extraction_offload import EXTRACTION_ADMISSION_FLAG, extract_off_loop
from crawlutron_admit.task_scope import Grace, NamedRegistry, TaskScope
from crawlutron_admit.values import Count, Duration
from crawlutron_extract import Quality
from tests._async_harnesses import collected_loop_failures
from tests._clocks import HANG_GUARD_SECONDS, lag_clock, recorder
from tests._extract_admission_harness import (
    await_extraction_quiescence,
    document_extraction_concurrency,
    extraction_is_quiescent,
    finish,
    held_saturated_gate,
)


def _hold_one() -> ExtractionGate:
    gate = ExtractionGate(1)
    assert gate.try_acquire(), "a free gate refused its first slot"
    return gate


def _release(gate: ExtractionGate) -> None:
    gate.release()


def _begin_abandoned(gate: ExtractionGate) -> None:
    assert gate.begin_abandoned(), "the first abandoned parse was refused"


def _end_abandoned(gate: ExtractionGate) -> None:
    gate.end_abandoned()


def _reset(gate: ExtractionGate) -> None:
    gate.reset()


_TRANSITIONS = [
    pytest.param(_release, lambda gate: gate.try_acquire(), False, id="release"),
    pytest.param(_begin_abandoned, lambda gate: gate.abandoned_blocks(), False, id="begin_abandoned"),
    pytest.param(_end_abandoned, lambda gate: not gate.abandoned_blocks(), True, id="end_abandoned"),
    pytest.param(_reset, lambda gate: gate.try_acquire(), False, id="reset"),
]


def _park_on_closed_loop(gate: ExtractionGate) -> tuple[object, list[object]]:
    events: list[object] = []
    loop = asyncio.new_event_loop()
    loop.set_exception_handler(lambda _loop, context: events.append(context))

    async def _park_once() -> object:
        waiting = asyncio.gather(gate.wait_for_change(HANG_GUARD_SECONDS))
        for _ in range(2):
            await asyncio.sleep(0)
        return waiting

    # Adopt the loop for this thread so the gather inside _park_once binds to it.
    asyncio.set_event_loop(loop)
    try:
        pending = loop.run_until_complete(_park_once())
    finally:
        loop.close()
        asyncio.set_event_loop(None)
    return pending, events


async def test_a_parked_admission_never_polls_with_positive_sleeps(monkeypatch):
    """Mutant M-polling-retained: restoring sleep(0.02) records a positive request."""
    capacity = document_extraction_concurrency()
    sleeps = recorder(monkeypatch)
    async with held_saturated_gate(capacity) as (release, holders):
        parked = asyncio.gather(extract_off_loop(b"%PDF-1.4 body", "application/pdf", deadline_seconds=30.0))
        for _ in range(4):
            await asyncio.sleep(0)
        parked_done = parked.done()
        non_vacuous = any(delay == 0 for delay in sleeps.delays)
        positive = [delay for delay in sleeps.delays if delay > 0]
        release.set()
        await finish(holders, "the admitted holders")
        await finish(parked, "the parked admission")
    assert not parked_done, "the parked admission finished while every slot was held"
    assert non_vacuous, "the sleep recorder never observed a yield, so it proved nothing"
    assert positive == [], f"a parked admission polled with positive sleeps: {positive!r}"


async def test_a_release_with_no_waiter_latches_one_wake_and_consumes_it_once():
    """Mutant M-lost-wake: dropping the latch strands the next waiter."""
    gate = _hold_one()
    gate.release()
    assert await gate.wait_for_change(0.0) is True, "the edge set before the wait was lost"
    assert await gate.wait_for_change(0.0) is False, "one set woke two waits"
    assert await ExtractionGate(1).wait_for_change(0.0) is False, "an idle gate reported a transition"


async def test_one_release_wakes_the_parked_waiter_once_and_arms_no_double_wake():
    """Mutant M-double-wake: latching after a wake would answer the next wait True."""
    gate = _hold_one()

    async def _release_later() -> None:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        gate.release()

    woke, _ = await asyncio.gather(gate.wait_for_change(HANG_GUARD_SECONDS), _release_later())
    assert woke is True, "the parked waiter never woke on the release"
    assert await gate.wait_for_change(0.0) is False, "the release was observed a second time"


@pytest.mark.parametrize(("transition", "check", "pre_abandoned"), _TRANSITIONS)
async def test_every_gate_transition_wakes_a_parked_waiter(
    transition: Callable[[ExtractionGate], None],
    check: Callable[[ExtractionGate], bool],
    pre_abandoned: bool,
) -> None:
    """Mutant M-missing-transition-signal: one dropped set strands its waiter."""
    gate = _hold_one()
    if pre_abandoned:
        _begin_abandoned(gate)
        assert await gate.wait_for_change(0.0) is True, "the setup wake was not latched"

    async def _transition() -> None:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        transition(gate)

    woke, _ = await asyncio.gather(gate.wait_for_change(HANG_GUARD_SECONDS), _transition())
    assert woke is True, f"the {transition.__name__} transition left the parked waiter asleep"
    assert check(gate), f"the {transition.__name__} transition did not commit its expected state"


async def test_an_empty_reset_leaves_no_pending_wake():
    """Mutant M-no-reset-channel: reset's set latches a wake the clear must drop."""
    gate = ExtractionGate(1)
    gate.reset()
    assert await gate.wait_for_change(0.0) is False, "reset left a wake for the next waiter"


async def test_a_release_after_a_waiter_loop_closed_is_clean_and_frees_the_gate():
    """Mutant M-closed-loop: resolving a closed waiter loop raises from release()."""
    gate = _hold_one()
    pending, events = await asyncio.to_thread(_park_on_closed_loop, gate)
    with collected_loop_failures() as loop_failures:
        await asyncio.to_thread(gate.release)
        freed = gate.try_acquire()
        del pending
        gc.collect()
    assert loop_failures == [], f"a closed waiter loop escaped into the live loop: {loop_failures!r}"
    assert events == [], f"the closed waiter loop reported an exception: {events!r}"
    assert freed is True, "the release did not free the gate slot"


async def test_a_cancelled_parked_admission_propagates_and_retires_no_slot():
    """Mutant M-cancel-swallowed or M-slot-leak: cancellation must not read as refusal."""
    capacity = document_extraction_concurrency()
    scope = TaskScope.process(
        registry=NamedRegistry("test:cancelled-admission", Count(2), Duration(HANG_GUARD_SECONDS)),
        grace=Grace(HANG_GUARD_SECONDS),
    )
    cancelled = False
    async with held_saturated_gate(capacity) as (release, holders):
        waiting = scope.spawn_now(
            lambda: extract_off_loop(b"%PDF-1.4 body", "application/pdf", deadline_seconds=30.0)
        )
        for _ in range(4):
            await asyncio.sleep(0)
        parked_done = waiting.task.done()
        scope.stop_now(waiting)
        try:
            await finish(waiting.task, "the cancelled admission")
        except asyncio.CancelledError:
            cancelled = True
        finally:
            release.set()
            await finish(holders, "the admitted holders")
            await scope.stop(waiting, Grace(HANG_GUARD_SECONDS))
    assert not parked_done, "the parked submission finished before cancellation"
    assert cancelled is True, "a cancelled admission returned a refusal instead of CancelledError"
    await await_extraction_quiescence("the cancelled admission never settled the gate")
    assert extraction_is_quiescent(), "the cancelled admission left gate state behind"
    slot = await offload_mod.reserve_document_slot(1.0)
    assert slot is not None, "the gate refused a free slot after a cancelled admission"
    slot.release()
    await await_extraction_quiescence("the next admission never returned its slot")


async def test_a_spent_scripted_budget_refuses_before_any_signal_wait(monkeypatch, caplog):
    """Mutant M-timeout-ignored: a spent budget refuses before any wait_for_change.

    The lag clock overshoots per read, so the allowance is spent on the first read
    and the refusal fires without the gate ever waiting.
    """
    monkeypatch.setattr(offload_mod, "time", types.SimpleNamespace(monotonic=lag_clock(0.0, 10.0)))
    recorded: list[float | None] = []
    original_wait_for_change = ExtractionGate.wait_for_change

    async def counted_wait_for_change(self, timeout: float | None = None) -> bool:
        recorded.append(timeout)
        return await original_wait_for_change(self, timeout)

    monkeypatch.setattr(ExtractionGate, "wait_for_change", counted_wait_for_change)
    capacity = document_extraction_concurrency()
    async with held_saturated_gate(capacity) as (release, holders):
        refused = await finish(
            extract_off_loop(b"%PDF-1.4 body", "application/pdf", deadline_seconds=30.0),
            "the spent-budget refusal",
        )
        release.set()
        await finish(holders, "the admitted holders")
    assert refused.quality is Quality.FAILED, "a saturated admission read as parsed text"
    assert refused.flags == [EXTRACTION_ADMISSION_FLAG], (
        f"a saturated admission named the wrong refusal: {refused.flags!r}"
    )
    assert "no document slot within" in caplog.text, "the saturation refusal was silent"
    assert recorded == [], f"a spent budget still awaited a wake: {recorded!r}"
