"""EffectContainer outcome classification, carriers, and the fail-closed helper."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace

import pytest

from crawlutron.service import effects
from crawlutron.service.effects import (
    EffectContainer,
    EffectKind,
    EffectOutcome,
    EffectResult,
    container_effect,
)
from crawlutron.service.errors import DomainError
from crawlutron.storage.safe_db import StorageBusy, StorageError
from crawlutron_admit.task_scope import Grace, NamedRegistry, TaskScope
from crawlutron_admit.values import Count, Duration
from safe_url.url_redaction import redact_urls_in_text
from tests._clocks import stalled_loop_clock, stepped_clock


class _EffectBaseException(BaseException):
    """An op-raised BaseException that must propagate without classification."""


def _fetch_container() -> EffectContainer:
    return EffectContainer(concurrency_per_kind={EffectKind.FETCH: 1})


async def _run_fetch(
    op: Callable[[], Awaitable[object]], *, caller_timeout_seconds: float = 1.0
) -> EffectResult:
    return await _fetch_container().run(EffectKind.FETCH, op, caller_timeout_seconds=caller_timeout_seconds)


def _use_stepped_readings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(effects, "time", SimpleNamespace(monotonic=stepped_clock([10.0, 12.5])))


async def test_domain_error_op_is_failure_and_container_effect_reraises_same_refusal():
    """Mutants: remove DomainError arm, reclassify FAILURE as CRASHED, drop refusal carrier."""
    refusal = DomainError(409, "crawl_conflict", "crawl already finished", {"state": "done"})

    async def _op() -> None:
        raise refusal

    result = await _run_fetch(_op)
    assert result.kind is EffectKind.FETCH
    assert result.outcome is EffectOutcome.FAILURE
    assert result.error == "crawl already finished"
    assert result.error_code == "crawl_conflict"
    assert result.refusal is refusal
    assert result.cause is None
    with pytest.raises(DomainError) as excinfo:
        await container_effect(_fetch_container(), EffectKind.FETCH, _op, timeout_seconds=1.0)
    assert excinfo.value is refusal
    assert excinfo.value.status == 409
    assert excinfo.value.code == "crawl_conflict"
    assert excinfo.value.message == "crawl already finished"
    assert excinfo.value.details == {"state": "done"}


async def test_unexpected_exception_is_crashed_with_redacted_error_and_cause():
    """Mutants: remove Exception arm, drop redaction, reclassify CRASHED as FAILURE."""
    secret_text = "boom https://user:secret@example.com/path?token=s3cr3t"
    expected_error = "boom https://[REDACTED]@example.com/path?token=[REDACTED]"
    crash = ValueError(secret_text)

    async def _op() -> str:
        raise crash

    result = await _run_fetch(_op)
    assert result.outcome is EffectOutcome.CRASHED
    assert result.error_code == "effect_crashed"
    assert result.error == expected_error
    assert expected_error == redact_urls_in_text(secret_text)
    assert result.error == redact_urls_in_text(secret_text)
    assert result.refusal is None
    assert result.cause is crash
    with pytest.raises(effects.EffectCrashError) as excinfo:
        await container_effect(_fetch_container(), EffectKind.FETCH, _op, timeout_seconds=1.0)
    assert str(excinfo.value) == expected_error
    assert excinfo.value.code == "effect_crashed"
    assert excinfo.value.__cause__ is crash


async def test_pass_through_exception_propagates_unchanged():
    """Mutant: classifying a pass-through ValueError as CRASHED loses door taxonomy."""
    refusal = ValueError("invalid_url")

    async def _op() -> None:
        raise refusal

    with pytest.raises(ValueError) as excinfo:
        await _fetch_container().run(
            EffectKind.FETCH,
            _op,
            caller_timeout_seconds=1.0,
            pass_through=(ValueError,),
        )
    assert excinfo.value is refusal


async def test_container_deadline_expiry_is_timed_out():
    """Mutants: expired check inside async with, or wait_for, loses TIMED_OUT."""
    container = EffectContainer(concurrency_per_kind={EffectKind.FETCH: 1})

    async def _hang() -> None:
        await asyncio.Event().wait()

    result = await container.run(EffectKind.FETCH, _hang, caller_timeout_seconds=0.01)
    assert result.outcome is EffectOutcome.TIMED_OUT
    assert result.kind is EffectKind.FETCH
    assert result.error == "effect timed out"
    assert result.error_code == "effect_timeout"
    assert result.refusal is None
    assert result.cause is None


async def test_op_raised_timeout_error_is_crashed_not_deadline_expiry():
    """Mutants: wait_for/timeout relabels op TimeoutError TIMED_OUT; expired check missing."""
    op_timeout = TimeoutError("upstream connect timeout")

    async def _op() -> None:
        await asyncio.sleep(0)
        raise op_timeout

    result = await _fetch_container().run(EffectKind.FETCH, _op, caller_timeout_seconds=5.0)
    assert result.outcome is EffectOutcome.CRASHED
    assert result.error_code == "effect_crashed"
    assert result.error == "upstream connect timeout"
    assert result.refusal is None
    assert result.cause is op_timeout


async def test_effect_deadline_starts_only_after_the_semaphore_permit(monkeypatch):
    """Mutant: moving asyncio.timeout outside the semaphore expires a queued waiter."""
    stalled_loop_clock(monkeypatch, jump=1.0, arm_below=0.1)
    container = EffectContainer(concurrency_per_kind={EffectKind.FETCH: 1})
    entered = asyncio.Event()
    release = asyncio.Event()
    registry = NamedRegistry("test:effect-deadline", Count(2), Duration(1.0))
    scope = TaskScope.process(registry=registry, grace=Grace(1.0))

    async def _hold() -> str:
        entered.set()
        await release.wait()
        return "held"

    async def _quick() -> str:
        return "quick"

    async with scope:
        holder = scope.spawn_now(lambda: container.run(EffectKind.FETCH, _hold, caller_timeout_seconds=5.0))
        await entered.wait()
        waiter = scope.spawn_now(lambda: container.run(EffectKind.FETCH, _quick, caller_timeout_seconds=0.05))
        for _ in range(3):
            await asyncio.sleep(0)
        assert not waiter.task.done(), "semaphore wait spent the effect deadline"
        release.set()
        waiter_result = await waiter.task
        holder_result = await holder.task
    assert waiter_result.outcome is EffectOutcome.SUCCESS
    assert holder_result.outcome is EffectOutcome.SUCCESS


async def test_cancelled_error_propagates_and_releases_the_semaphore():
    """Mutants: catching BaseException or returning CRASHED swallows cancellation."""
    container = _fetch_container()

    async def _cancelled() -> None:
        raise asyncio.CancelledError("stop now")

    with pytest.raises(asyncio.CancelledError) as excinfo:
        await container.run(EffectKind.FETCH, _cancelled, caller_timeout_seconds=1.0)
    assert str(excinfo.value) == "stop now"

    async def _ok() -> str:
        return "ok"

    result = await container.run(EffectKind.FETCH, _ok, caller_timeout_seconds=1.0)
    assert result.outcome is EffectOutcome.SUCCESS


async def test_non_cancellation_base_exception_propagates_unchanged():
    """Mutant: catching BaseException turns an op BaseException into CRASHED."""
    fatal = _EffectBaseException("fatal")
    container = _fetch_container()

    async def _op() -> None:
        raise fatal

    with pytest.raises(_EffectBaseException) as excinfo:
        await container.run(EffectKind.FETCH, _op, caller_timeout_seconds=1.0)
    assert excinfo.value is fatal


async def test_elapsed_seconds_is_the_exact_clock_delta_for_failure(monkeypatch):
    """Mutants: report 0.0, or compute elapsed from a second start reading."""
    _use_stepped_readings(monkeypatch)
    refusal = DomainError(409, "conflict", "done")

    async def _op() -> None:
        raise refusal

    result = await _run_fetch(_op)
    assert result.elapsed_seconds == 2.5
    assert result.outcome is EffectOutcome.FAILURE


async def test_elapsed_seconds_is_the_exact_clock_delta_for_success(monkeypatch):
    """Mutant: SUCCESS returns elapsed_seconds=0.0 instead of the clock delta."""
    _use_stepped_readings(monkeypatch)

    async def _op() -> str:
        return "ok"

    result = await _run_fetch(_op)
    assert result.outcome is EffectOutcome.SUCCESS
    assert result.elapsed_seconds == 2.5
    assert (result.error, result.error_code, result.refusal, result.cause) == (None, None, None, None)


async def test_elapsed_seconds_is_the_exact_clock_delta_for_crash(monkeypatch):
    """Mutant: CRASHED returns elapsed_seconds=0.0 instead of the clock delta."""
    _use_stepped_readings(monkeypatch)
    crash = RuntimeError("boom")

    async def _op() -> None:
        raise crash

    result = await _run_fetch(_op)
    assert result.outcome is EffectOutcome.CRASHED
    assert result.elapsed_seconds == 2.5
    assert result.cause is crash


async def test_elapsed_seconds_is_the_exact_clock_delta_for_timeout(monkeypatch):
    """Mutant: TIMED_OUT returns elapsed_seconds=0.0 instead of the clock delta."""
    _use_stepped_readings(monkeypatch)

    async def _hang() -> None:
        await asyncio.Event().wait()

    result = await _run_fetch(_hang, caller_timeout_seconds=0.01)
    assert result.outcome is EffectOutcome.TIMED_OUT
    assert result.elapsed_seconds == 2.5
    assert result.error == "effect timed out"
    assert result.error_code == "effect_timeout"


@pytest.mark.parametrize(
    ("error_code", "error", "expected_code", "expected_message"),
    [
        (None, None, "effect_failure", "effect failed"),
        ("refusal_code", None, "refusal_code", "effect failed"),
        (None, "exact failure", "effect_failure", "exact failure"),
        ("refusal_code", "exact failure", "refusal_code", "exact failure"),
    ],
)
def test_effect_failure_helper_falls_back_exactly(
    error_code: str | None, error: str | None, expected_code: str, expected_message: str
) -> None:
    """Mutant: wrong fallback code/message or missing FAILURE arm in the helper."""
    result = EffectResult(
        kind=EffectKind.FETCH,
        outcome=EffectOutcome.FAILURE,
        error=error,
        error_code=error_code,
    )
    with pytest.raises(DomainError) as excinfo:
        effects.raise_for_effect_failure(result)
    refusal = excinfo.value
    assert refusal.status == 500
    assert refusal.code == expected_code
    assert refusal.message == expected_message
    assert refusal.details is None


def test_effect_failure_helper_reraises_the_refusal_object() -> None:
    """Mutant: helper constructs a new DomainError instead of re-raising result.refusal."""
    refusal = DomainError(409, "conflict", "done", {"state": "done"})
    result = EffectResult(
        kind=EffectKind.FETCH,
        outcome=EffectOutcome.FAILURE,
        error="done",
        error_code="conflict",
        refusal=refusal,
    )
    with pytest.raises(DomainError) as excinfo:
        effects.raise_for_effect_failure(result)
    assert excinfo.value is refusal


@pytest.mark.parametrize(
    "result",
    [
        EffectResult(kind=EffectKind.FETCH, outcome=EffectOutcome.SUCCESS),
        EffectResult(
            kind=EffectKind.FETCH,
            outcome=EffectOutcome.TIMED_OUT,
            error="effect timed out",
            error_code="effect_timeout",
        ),
    ],
    ids=["success", "timed-out"],
)
def test_effect_failure_helper_is_a_noop_for_success_and_timed_out(result: EffectResult) -> None:
    """Mutant: helper raises for TIMED_OUT/SUCCESS outcomes."""
    effects.raise_for_effect_failure(result)
    assert result.outcome in (EffectOutcome.SUCCESS, EffectOutcome.TIMED_OUT)


@pytest.mark.parametrize(
    "cause",
    [StorageError("storage failed"), StorageBusy("database is locked")],
    ids=["base-storage", "busy-storage"],
)
def test_effect_crash_helper_reraises_storage_error_cause_identity(cause: StorageError) -> None:
    """Mutant: helper wraps StorageError in EffectCrashError, losing retry/PAUSE."""
    result = EffectResult(
        kind=EffectKind.FETCH,
        outcome=EffectOutcome.CRASHED,
        error=str(cause),
        error_code="effect_crashed",
        cause=cause,
    )
    with pytest.raises(StorageError) as excinfo:
        effects.raise_for_effect_failure(result)
    assert excinfo.value is cause


@pytest.mark.parametrize(
    ("error", "expected_message"),
    [(None, "effect crashed"), ("exact crash", "exact crash")],
)
def test_effect_crash_helper_raises_effect_crash_error_from_cause(
    error: str | None, expected_message: str
) -> None:
    """Mutant: helper fallback wrong, cause dropped, or EffectCrashError code wrong."""
    cause = ValueError("boom")
    result = EffectResult(
        kind=EffectKind.FETCH,
        outcome=EffectOutcome.CRASHED,
        error=error,
        error_code="effect_crashed",
        cause=cause,
    )
    with pytest.raises(effects.EffectCrashError) as excinfo:
        effects.raise_for_effect_failure(result)
    assert str(excinfo.value) == expected_message
    assert excinfo.value.__cause__ is cause
    assert excinfo.value.code == "effect_crashed"
