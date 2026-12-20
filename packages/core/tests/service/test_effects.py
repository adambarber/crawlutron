"""EffectContainer: bounded effect execution with per-kind semaphores."""

from __future__ import annotations

import asyncio
import threading

import pytest

from crawlutron.service.effects import (
    EffectBounds,
    EffectContainer,
    EffectKind,
    EffectOutcome,
    container_effect,
)
from crawlutron.service.errors import DomainError
from crawlutron_admit.task_scope import Grace, NamedRegistry, TaskScope
from crawlutron_admit.values import Count, Duration


def _bounds() -> EffectBounds:
    return EffectBounds(floor_seconds=0.0, min_seconds=0.0)


async def _sleep_forever() -> None:
    await asyncio.Event().wait()


def test_derive_timeout_caller_zero_min_wins() -> None:
    assert (
        EffectContainer.derive_timeout(caller_timeout_seconds=0.0, floor_seconds=5.0, min_seconds=10.0)
        == 10.0
    )


def test_derive_timeout_large_caller_caller_plus_floor_wins() -> None:
    assert (
        EffectContainer.derive_timeout(caller_timeout_seconds=100.0, floor_seconds=5.0, min_seconds=10.0)
        == 105.0
    )


def test_derive_timeout_floor_zero_caller_plus_min_logic() -> None:
    assert (
        EffectContainer.derive_timeout(caller_timeout_seconds=3.0, floor_seconds=0.0, min_seconds=10.0)
        == 10.0
    )


def test_derive_timeout_caller_below_min_min_wins() -> None:
    assert (
        EffectContainer.derive_timeout(caller_timeout_seconds=2.0, floor_seconds=5.0, min_seconds=10.0)
        == 10.0
    )


@pytest.mark.parametrize(
    ("caller", "floor", "minimum", "expected"),
    [
        (0.0, 5.0, 10.0, 10.0),
        (3.0, 5.0, 10.0, 10.0),
        (6.0, 5.0, 10.0, 11.0),
        (100.0, 5.0, 10.0, 105.0),
        (0.0, 0.0, 0.0, 0.0),
    ],
)
def test_derive_timeout_max_formula(caller: float, floor: float, minimum: float, expected: float) -> None:
    assert (
        EffectContainer.derive_timeout(
            caller_timeout_seconds=caller, floor_seconds=floor, min_seconds=minimum
        )
        == expected
    )


async def test_run_times_out_returns_timed_out() -> None:
    container = EffectContainer(concurrency_per_kind={EffectKind.FETCH: 1})

    result = await container.run(
        EffectKind.FETCH,
        _sleep_forever,
        caller_timeout_seconds=0.05,
        bounds=_bounds(),
    )
    assert result.outcome is EffectOutcome.TIMED_OUT
    assert result.kind is EffectKind.FETCH
    assert result.error_code == "effect_timeout"


async def test_run_derives_timeout_from_caller_argument_and_bounds_floor_min(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mutant: run ignoring bounds floor/min or deriving from a duplicated timeout."""
    container = EffectContainer(concurrency_per_kind={EffectKind.FETCH: 1})
    derived: list[tuple[float, float, float, float]] = []

    def _record(*, caller_timeout_seconds: float, floor_seconds: float, min_seconds: float) -> float:
        timeout = EffectContainer.derive_timeout(
            caller_timeout_seconds=caller_timeout_seconds,
            floor_seconds=floor_seconds,
            min_seconds=min_seconds,
        )
        derived.append((caller_timeout_seconds, floor_seconds, min_seconds, timeout))
        return timeout

    monkeypatch.setattr(container, "derive_timeout", _record)

    async def _work() -> str:
        return "ok"

    result = await container.run(
        EffectKind.FETCH,
        _work,
        caller_timeout_seconds=11.0,
        bounds=EffectBounds(floor_seconds=5.0, min_seconds=10.0),
    )
    assert result.outcome is EffectOutcome.SUCCESS
    assert derived == [(11.0, 5.0, 10.0, 16.0)]


async def test_run_success_path() -> None:
    container = EffectContainer(concurrency_per_kind={EffectKind.FETCH: 1})

    async def _work() -> int:
        await asyncio.sleep(0)
        return 7

    result = await container.run(
        EffectKind.FETCH,
        _work,
        caller_timeout_seconds=1.0,
        bounds=_bounds(),
    )
    assert result.outcome is EffectOutcome.SUCCESS
    assert result.elapsed_seconds >= 0.0


async def test_run_releases_semaphore_after_cancellation() -> None:
    container = EffectContainer(concurrency_per_kind={EffectKind.FETCH: 1})

    task = asyncio.create_task(
        container.run(
            EffectKind.FETCH,
            _sleep_forever,
            caller_timeout_seconds=1.0,
            bounds=_bounds(),
        )
    )
    await asyncio.sleep(0)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    # A second run must acquire immediately: the slot was released.
    result = await container.run(
        EffectKind.FETCH,
        lambda: asyncio.sleep(0),
        caller_timeout_seconds=1.0,
        bounds=_bounds(),
    )
    assert result.outcome is EffectOutcome.SUCCESS


async def test_fetch_door_records_elapsed() -> None:
    container = EffectContainer(concurrency_per_kind={EffectKind.FETCH: 8})
    result = await container.fetch(
        url="https://example.com/",
        timeout_seconds=0.01,
        caller_timeout_seconds=1.0,
    )
    assert result.kind is EffectKind.FETCH
    assert result.outcome is EffectOutcome.SUCCESS
    assert result.elapsed_seconds >= 0.0


async def test_container_effect_raises_domain_error_on_timeout() -> None:
    """A timed-out effect must surface a typed refusal, not an unhandled
    IndexError from indexing an empty result holder (#1121)."""
    container = EffectContainer(concurrency_per_kind={EffectKind.FETCH: 1})

    async def _never() -> None:
        await asyncio.Event().wait()

    with pytest.raises(DomainError) as excinfo:
        await container_effect(
            container,
            EffectKind.FETCH,
            _never,
            timeout_seconds=0.05,
        )
    assert excinfo.value.code == "effect_timeout"


async def test_container_effect_returns_captured_value_on_success() -> None:
    """The happy path still returns the op's value after the timeout guard."""
    container = EffectContainer(concurrency_per_kind={EffectKind.FETCH: 1})

    async def _work() -> int:
        return 42

    assert await container_effect(container, EffectKind.FETCH, _work, timeout_seconds=1.0) == 42


async def _assert_db_write_permit_outlives_thread(container: EffectContainer, *, cancel: bool) -> None:
    """A timed-out or cancelled caller must not free the width-1 permit early."""
    entered = threading.Event()
    release = threading.Event()
    second_entered = threading.Event()
    registry = NamedRegistry("test:db-write-permit", Count(2), Duration(1.0))
    scope = TaskScope.process(registry=registry, grace=Grace(1.0))

    def first_txn() -> str:
        entered.set()
        assert release.wait(2.0)
        return "first"

    def second_txn() -> str:
        second_entered.set()
        return "second"

    async with scope:
        first = scope.spawn_now(lambda: container.db_write(first_txn, timeout_seconds=0.1))
        assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2.0), 2.0)
        if cancel:
            await scope.stop(first, Grace(1.0))
            assert first.task.cancelled()
        else:
            done, pending = await asyncio.wait({first.task}, timeout=2.0)
            assert done and not pending
            assert isinstance(next(iter(done)).exception(), asyncio.TimeoutError)

        second = scope.spawn_now(lambda: container.db_write(second_txn, timeout_seconds=2.0))
        await asyncio.sleep(0)
        assert not second_entered.is_set()
        release.set()
        done, pending = await asyncio.wait({second.task}, timeout=2.0)
        assert done and not pending
        assert next(iter(done)).result() == "second"


async def test_db_write_permit_survives_timeout() -> None:
    await _assert_db_write_permit_outlives_thread(EffectContainer(), cancel=False)


async def test_db_write_permit_survives_cancellation() -> None:
    await _assert_db_write_permit_outlives_thread(EffectContainer(), cancel=True)
