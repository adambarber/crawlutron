"""TaskScope mechanism in isolation: spawn/stop/grace/refusal/named registry."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from crawlutron_admit import Count, Duration
from crawlutron_admit import task_scope as scope_module
from crawlutron_admit.task_scope import (
    Grace,
    Handle,
    NamedRegistry,
    RefusalReason,
    ScopeRefused,
)
from tests.admission._task_scope_harness import (
    assert_lease_released,
    assert_task_is_registered_live,
    assert_unregistered_refused,
    completes_on_cancel,
    fresh_scope,
    lease_scope,
    never,
    process_scope,
    process_scope_context,
    refuse_stop,
    spawn_and_stop,
    spawn_two_and_exit,
    stuck_task,
)


async def test_spawn_returns_a_registered_task_handle() -> None:
    async with lease_scope() as (_, scope, _):
        handle = await scope.spawn(never)
        assert_task_is_registered_live(handle, scope)


async def test_stop_cancels_and_awaits_the_task() -> None:
    async with lease_scope() as (_, scope, _):
        handle = await spawn_and_stop(scope)
        assert handle.task.done()
        with pytest.raises(asyncio.CancelledError):
            handle.task.result()
        assert scope.registry.active.value == 0


async def test_stop_grace_exceeded_refuses_by_name_without_hanging() -> None:
    async with lease_scope() as (_, scope, _):
        async with stuck_task(scope, guard=1.0) as handle:
            caught = await refuse_stop(scope, handle, Grace(0.01), guard=1.0)
            assert caught.reason is RefusalReason.RESOURCE_PRESSURE
            assert isinstance(caught.limit, Count)
            assert isinstance(caught.retry_after, Duration)


async def test_stop_of_unregistered_target_refuses_with_typed_fields() -> None:
    async with lease_scope() as (_, scope, _):
        await assert_unregistered_refused(scope)


async def test_the_unregistered_cleanup_is_bounded_by_the_hang_guard(monkeypatch) -> None:
    """Kills the mutant that drops wait_for from assert_unregistered_refused's cleanup."""
    from tests.admission import _task_scope_harness as harness

    recorded: list[float] = []
    real_wait_for = asyncio.wait_for

    async def recording_wait_for(awaitable, timeout):
        recorded.append(timeout)
        return await real_wait_for(awaitable, timeout)

    async with lease_scope() as (_, scope, _):
        monkeypatch.setattr(harness.asyncio, "wait_for", recording_wait_for)
        monkeypatch.setattr(harness, "HANG_GUARD_SECONDS", 4.25)
        await assert_unregistered_refused(scope)
        assert recorded == [4.25]


async def test_repeated_stop_of_known_handle_is_idempotent() -> None:
    async with lease_scope() as (_, scope, _):
        handle = await spawn_and_stop(scope)
        await scope.stop(handle, Grace(0.1))
        assert scope.registry.active.value == 0


async def test_scope_exit_stops_all_then_releases_lease() -> None:
    cm, scope, _, granted = await fresh_scope()
    first, second = await spawn_two_and_exit(scope)
    assert first.task.done() and second.task.done()
    assert first.task.cancelled() and second.task.cancelled()
    await assert_lease_released(scope, granted, cm)


async def test_scope_exit_stops_siblings_when_one_task_raises_on_cancel() -> None:
    started = asyncio.Event()

    async def raises_on_cancel() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise ValueError("work failed while stopping") from None

    cm, scope, _, granted = await fresh_scope()
    await scope.spawn(raises_on_cancel)
    sibling = await scope.spawn(never)
    await asyncio.wait_for(started.wait(), 1.0)
    try:
        await scope.__aexit__(None, None, None)
    finally:
        sibling.task.cancel()
        await asyncio.wait_for(asyncio.gather(sibling.task, return_exceptions=True), 1.0)
    assert sibling.task.cancelled()
    await assert_lease_released(scope, granted, cm)


def test_named_registry_refuses_at_its_own_limit() -> None:
    registry = NamedRegistry("ratelimit:anon:ip-address", Count(1), Duration(0.5))
    registry.admit()
    with pytest.raises(ScopeRefused) as caught:
        registry.admit()
    assert caught.value.reason is RefusalReason.RESOURCE_PRESSURE
    assert caught.value.limit == Count(1)
    assert caught.value.retry_after == Duration(0.5)
    registry.release()
    registry.admit()


def test_named_registry_release_refuses_underflow() -> None:
    registry = NamedRegistry("ratelimit:anon:ip-address", Count(1), Duration(0.5))
    with pytest.raises(ValueError):
        registry.release()


async def test_refused_spawn_never_constructs_the_work() -> None:
    async with lease_scope() as (_, scope, _):
        constructed = False

        def factory():
            nonlocal constructed
            constructed = True
            return never()

        await scope.spawn(never)
        await scope.spawn(never)
        with pytest.raises(ScopeRefused) as caught:
            await scope.spawn(factory)
        assert caught.value.reason is RefusalReason.RESOURCE_PRESSURE
        assert constructed is False


def test_grace_is_bounded_finite_and_nonnegative() -> None:
    with pytest.raises(ValueError):
        Grace(-0.1)
    with pytest.raises(ValueError):
        Grace(float("inf"))
    with pytest.raises(ValueError):
        Grace(float("nan"))
    with pytest.raises(ValueError):
        Grace(1e9)
    assert Grace(0.0).value == 0.0


def test_refusal_is_never_empty() -> None:
    refusal = ScopeRefused(
        reason=RefusalReason.TARGET_NOT_REGISTERED,
        limit=Count(1),
        retry_after=Duration(0.25),
    )
    assert refusal.reason is RefusalReason.TARGET_NOT_REGISTERED
    assert refusal.limit == Count(1)
    assert refusal.retry_after == Duration(0.25)
    assert str(refusal)


def test_module_stays_pure_and_io_free() -> None:
    source = Path(scope_module.__file__).read_text()
    core_import = re.compile(r"^\s*(from|import)\s+crawlutron(\.|\s|$)")
    for line in source.splitlines():
        assert core_import.search(line) is None, f"impure core import: {line!r}"
    for banned in ("sqlite3", "socket", "aiohttp", "pathlib", "open("):
        assert banned not in source


async def test_process_scope_spawns_and_stops_without_a_lease() -> None:
    async with process_scope_context() as scope:
        handle = await spawn_and_stop(scope)
        assert isinstance(handle.task, asyncio.Task)
        assert handle.task.done()
        assert scope.registry.active.value == 0


async def test_process_scope_exit_stops_all_without_a_lease() -> None:
    scope = process_scope()
    first, second = await spawn_two_and_exit(scope)
    assert first.task.cancelled() and second.task.cancelled()
    assert scope.registry.active.value == 0


async def test_process_scope_refusals_match_the_leased_door() -> None:
    async with process_scope_context(limit=1) as scope:
        await scope.spawn(never)
        with pytest.raises(ScopeRefused) as caught:
            await scope.spawn(never)
        assert caught.value.reason is RefusalReason.RESOURCE_PRESSURE
        assert caught.value.limit == Count(1)
        assert isinstance(caught.value.retry_after, Duration)
        stray = asyncio.create_task(never())
        try:
            with pytest.raises(ScopeRefused) as foreign:
                await scope.stop(Handle(id="never-registered", task=stray), Grace(0.1))
            assert foreign.value.reason is RefusalReason.TARGET_NOT_REGISTERED
            assert foreign.value.limit == scope.registry.limit
            assert foreign.value.retry_after == scope.registry.retry_after
        finally:
            stray.cancel()
            await asyncio.gather(stray, return_exceptions=True)


async def test_process_scope_stop_releases_the_registry_slot() -> None:
    async with process_scope_context(limit=1) as scope:
        first = await scope.spawn(never)
        await scope.stop(first, Grace(0.1))
        second = await scope.spawn(never)
        assert isinstance(second.task, asyncio.Task)


async def test_spawn_now_registers_a_task_from_sync_code() -> None:
    async with process_scope_context() as scope:
        handle = scope.spawn_now(never)
        assert_task_is_registered_live(handle, scope)


async def test_stop_now_cancels_and_releases_when_task_completes() -> None:
    async with process_scope_context() as scope:
        handle = scope.spawn_now(completes_on_cancel)
        scope.stop_now(handle)
        # Wait for task to complete so done callback fires
        await asyncio.wait_for(asyncio.gather(handle.task, return_exceptions=True), 1.0)
        assert handle.task.cancelled()
        assert scope.registry.active.value == 0


async def test_adopt_registers_a_running_task_for_door_stop() -> None:
    async with process_scope_context() as scope:
        running = asyncio.create_task(never())
        handle = scope.adopt(running)
        assert handle.task is running
        assert scope.registry.active.value == 1
        await scope.stop(handle, Grace(0.1))
        assert running.cancelled()
        assert scope.registry.active.value == 0
