"""Resource-adaptive admission control: CPU, loop lag, workers, policy."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, cast

from crawlutron.config.env import get_env_int
from crawlutron.runtime.capacity_sensing import register as register_capacity_sensing
from crawlutron.runtime.resource_budget import (
    BROWSER_RAM_FRACTION,
    BROWSER_RSS_BYTES,
    MAX_HTTP_CONCURRENCY,
    available_cpus,
    derived_browser_pool_ceiling,
    doc_worker_count,
    worker_count,
)
from crawlutron_admit import (
    AdmissionGate,
    Bytes,
    Cost,
    Count,
    FloorDivisor,
    Instant,
    LaneId,
    LaneSpec,
    Limits,
    MinAll,
    Multiplier,
    PacingPolicy,
    Ratio,
    ResourceId,
    RideCpuWhenFree,
    Sensing,
    SensorBinding,
    Signal,
    Want,
)
from crawlutron_admit.gauge import ResourceGauge as KernelResourceGauge
from crawlutron_admit.sensing.pressure_gates import CpuGate, ResourceGate
from crawlutron_admit.sensing.pressure_memory import read_memory_stats
from crawlutron_admit.sensing.pressure_probes import LoopLagProbe, read_cpu_quota, read_cpu_usage_seconds

register_capacity_sensing()

if TYPE_CHECKING:
    from crawlutron.orchestration.resource_governor import ResourceGovernor

__all__ = [
    "CpuGate",
    "LoopLagProbe",
    "ResourceGate",
    "build_admission_gate",
    "default_executor_workers",
    "derived_global_concurrency",
    "kernel_admit",
    "kernel_lane_specs",
    "read_cpu_quota",
    "read_cpu_usage_seconds",
]


# --- Two-tier weighted admission ---


def _task_ram_weight(value: int) -> int | None:
    """Refuse a weight that is not one: zero would leave the lane enforcing nothing (#1899)."""
    return value if value > 0 else None


_HTTP_TASK_RAM_BYTES = get_env_int(
    "CRAWLUTRON_HTTP_TASK_RAM_BYTES",
    48 * 1024 * 1024,
    validate=_task_ram_weight,
    validate_event="task_ram_weight_out_of_range",
)


# Deliberately below the measured 600-900 MiB renderer RSS (see browser_pool.py):
# it is the admission weight per browser task, so raising it lowers concurrency.
_BROWSER_TASK_RAM_BYTES = get_env_int(
    "CRAWLUTRON_BROWSER_TASK_RAM_BYTES",
    700 * 1024 * 1024,
    validate=_task_ram_weight,
    validate_event="task_ram_weight_out_of_range",
)


# Fixed per-process reservation (in-house document extractor + parsers load once, live forever);
# conservative end of the measured 100-300 MiB because the ceiling OOM-kills.
_DOC_TASK_RAM_BYTES = get_env_int(
    "CRAWLUTRON_DOC_TASK_RAM_BYTES",
    300 * 1024 * 1024,
    validate=_task_ram_weight,
    validate_event="task_ram_weight_out_of_range",
)


# The shared asyncio.to_thread pool: the interpreter's implicit default is
# min(32, cpu+4) queued unboundedly; the floor keeps small boxes responsive.
_DEFAULT_EXECUTOR_FLOOR = 8
_DEFAULT_EXECUTOR_CAP = 32


def default_executor_workers() -> int:
    """Thread count for the loop's shared default executor, env-overridable."""
    cpus = available_cpus()
    derived = min(_DEFAULT_EXECUTOR_CAP, int(cpus) + 4)
    try:
        configured = get_env_int("CRAWLUTRON_DEFAULT_EXECUTOR_WORKERS", derived, lo=1)
    except ValueError:
        configured = _DEFAULT_EXECUTOR_FLOOR
    return max(_DEFAULT_EXECUTOR_FLOOR, min(_DEFAULT_EXECUTOR_CAP, configured))


# --- Admission sizing: the resource-derived widths live in resource_budget (#1649) ---


def derived_global_concurrency(*, limit_bytes: int | None = None) -> int:
    """Per-crawl in-flight budget: the RAM-derived HTTP capacity of this box.

    The same figure weighted admission enforces, so the scheduler's default
    budget cannot promise more connections than the machine can sustain.
    """
    limit = limit_bytes if limit_bytes is not None else (read_memory_stats().total_bytes or 0)
    pool = derive_browser_pool_size(limit if limit > 0 else None)
    return max(1, max_http_concurrency_for(limit, pool, doc_workers=doc_worker_count()))


def derive_browser_pool_size(limit_bytes: int | None = None, *, worker_index: int | None = None) -> int:
    """Browser-pool size for this process from cgroup memory limit or explicit fleet size.

    Explicit size is a fleet budget distributed across workers without exceeding total.
    """
    workers = worker_count()
    explicit = get_env_int("CRAWLUTRON_BROWSER_POOL_SIZE", 0, lo=0)
    if explicit > 0:
        if explicit < workers:
            raise ValueError(f"explicit browser pool size {explicit} is less than worker count {workers}")
        base = explicit // workers
        remainder = explicit % workers
        if worker_index is None:
            return base
        return base + (1 if worker_index < remainder else 0)
    limit = limit_bytes if limit_bytes is not None else read_memory_stats().total_bytes
    if limit and limit > 0:
        # A fleet ceiling, not per-process: undivided, N workers each take
        # the full cap, which is N times the number it names.
        cap = max(1, derived_browser_pool_ceiling(limit) // workers)
        budget = int(limit * BROWSER_RAM_FRACTION) // workers
        size = max(1, budget // BROWSER_RSS_BYTES)
        return min(size, cap)
    return 1


def max_http_concurrency_for(
    limit_bytes: int,
    pool_size: int,
    *,
    http_task_bytes: int = _HTTP_TASK_RAM_BYTES,
    browser_task_bytes: int = _BROWSER_TASK_RAM_BYTES,
    doc_workers: int = 0,
    doc_task_bytes: int = _DOC_TASK_RAM_BYTES,
) -> int:
    """Admission's HTTP concurrency ceiling *for this process*: reserve the fixed
    pools' RAM, then divide the remainder by the per-task estimate. The reserve
    is a fleet quantity, multiplied before the division so this worker's share stays honest.
    """
    workers = worker_count()
    limit = max(limit_bytes, 256 * 1024 * 1024)
    per_worker_reserve = pool_size * browser_task_bytes + doc_workers * doc_task_bytes
    free = max(0, limit - workers * per_worker_reserve) // workers
    return max(1, min(MAX_HTTP_CONCURRENCY, free // max(1, http_task_bytes)))


@dataclass(frozen=True)
class TaskRamBudget:
    """The per-task RAM weights admission sizing is derived from, as one value.
    The weights used to be two keyword-only parameter lists that had to agree;
    binding them into one value means adding a weight edits a dataclass, not two signatures.
    """

    http_task_bytes: int = _HTTP_TASK_RAM_BYTES
    browser_task_bytes: int = _BROWSER_TASK_RAM_BYTES
    doc_workers: int = 0
    doc_task_bytes: int = _DOC_TASK_RAM_BYTES


@dataclass
class AdmissionPolicy:
    """Sizing inputs for the kernel gate's lane specs (all in bytes / counts)."""

    http_task_bytes: int
    browser_task_bytes: int
    browser_pool_reserve_bytes: int
    max_http_concurrency: int
    max_browser_concurrency: int
    # The doc pool is a fixed RAM consumer like the browser pool; surfaced
    # separately so a caller sees spend committed before any task is admitted.
    doc_pool_reserve_bytes: int = 0
    # The RAM fraction derive_browser_pool_size assumed the pool may hold; the
    # tier never shrinks against its own reserve, only surplus yields capacity.
    browser_ram_fraction: float = BROWSER_RAM_FRACTION


def build_admission_policy(
    limit_bytes: int,
    *,
    pool_size: int,
    max_concurrent_pages: int,
    budget: TaskRamBudget | None = None,
) -> AdmissionPolicy:
    """Derive an admission policy from the memory limit plus the fixed pools.
    The four sizing weights arrive as one ``TaskRamBudget`` (they were four
    parameters in two places); the budget passes through to the HTTP ceiling unchanged.
    """
    sizing = budget or TaskRamBudget()
    limit = max(limit_bytes, 256 * 1024 * 1024)
    return AdmissionPolicy(
        http_task_bytes=sizing.http_task_bytes,
        browser_task_bytes=sizing.browser_task_bytes,
        browser_pool_reserve_bytes=pool_size * sizing.browser_task_bytes,
        max_http_concurrency=max_http_concurrency_for(
            limit,
            pool_size,
            http_task_bytes=sizing.http_task_bytes,
            browser_task_bytes=sizing.browser_task_bytes,
            doc_workers=sizing.doc_workers,
            doc_task_bytes=sizing.doc_task_bytes,
        ),
        max_browser_concurrency=max(1, pool_size * max_concurrent_pages),
        doc_pool_reserve_bytes=sizing.doc_workers * sizing.doc_task_bytes,
    )


def kernel_lane_specs(policy: AdmissionPolicy, budget: TaskRamBudget) -> dict[LaneId, LaneSpec]:
    """The two kernel LaneSpecs for one sized policy (C3, seam-only).

    HTTP->GENERAL, BROWSER->HEAVY (spec 2); ceilings are the RAM-derived tier
    caps and per-unit costs are the task RAM weights, all in bytes.
    """
    return {
        # Item 7: cheap HTTP work rides the CPU scale when CPU headroom > 0.5,
        # escaping the memory held by browser processes. HEAVY stays min-all.
        LaneId.GENERAL: LaneSpec(
            ceiling=Count(policy.max_http_concurrency),
            cost=Cost(Bytes(budget.http_task_bytes)),
            scale_source=RideCpuWhenFree(Ratio(0.5)),
        ),
        LaneId.HEAVY: LaneSpec(
            ceiling=Count(policy.max_browser_concurrency),
            cost=Cost(Bytes(budget.browser_task_bytes)),
            scale_source=MinAll(),
        ),
    }


class _GaugeSurface(Protocol):
    """The seam's structural gate door: the ratio surface satisfied by both the
    real ResourceGate and the pure FakeResourceGauge."""

    def memory_ratio(self) -> float: ...

    def cpu_ratio(self) -> float: ...


class _SeamGauge(KernelResourceGauge):
    """A kernel gauge over one seam ratio reader and its sample readiness.

    ``warm`` is the owning sub-gate's readiness door, so a CPU-cold host is a cold
    start at the seam too: bounded probe, no ramp growth.
    """

    def __init__(self, ratio: Callable[[], float], warm: Callable[[], bool]) -> None:
        self._ratio = ratio
        self._warm = warm

    def is_warm(self) -> bool:
        return self._warm()

    def read_usage(self) -> Ratio:
        return Ratio(max(0.0, min(1.0, self._ratio())))

    def last_sample_age(self, now: float) -> float:
        return 0.0


class _MonotonicClock:
    """The kernel's monotonic Clock bound to the real monotonic timeline."""

    def now(self) -> Instant:
        return Instant.of(time.monotonic())


def _seam_signal() -> Signal:
    """A fresh Signal for one kernel gate: edge-triggered, cross-thread safe."""

    class _FutureSignal:
        """Each ``wait`` allocates a fresh future, so no waiter inherits another's
        wake; a ``set`` with no parked waiter is remembered, because the park loop
        re-decides only after waking and PARK re-checks under the stale bound.
        """

        def __init__(self) -> None:
            self._waiters: list[asyncio.Future[bool]] = []
            self._lock = threading.Lock()
            self._loop: asyncio.AbstractEventLoop | None = None
            self._pending = False

        async def wait(self, timeout: float | None = None) -> bool:
            loop = asyncio.get_running_loop()
            with self._lock:
                if self._pending:
                    self._pending = False
                    return True
                fut: asyncio.Future[bool] = loop.create_future()
                self._loop = loop
                self._waiters.append(fut)
            try:
                return await asyncio.wait_for(fut, timeout)
            except TimeoutError:
                return False
            finally:
                with self._lock:
                    if fut in self._waiters:
                        self._waiters.remove(fut)

        def set(self) -> None:
            with self._lock:
                loop = self._loop
                waiters = self._waiters[:]
                self._waiters.clear()
                if not waiters:
                    self._pending = True
                    return
            if loop is None:
                return  # no waiter has ever waited: nothing to wake
            for fut in waiters:
                loop.call_soon_threadsafe(self._wake, fut)

        def _wake(self, fut: asyncio.Future[bool]) -> None:
            """Resolve one parked waiter; tolerant of a concurrent timeout/cancel."""
            if not fut.done():
                fut.set_result(True)

        def clear(self) -> None:
            """No-op: an edge-triggered signal has no level latch to clear."""

    return _FutureSignal()


def _subgate_limits(gate: _GaugeSurface, which: str, default_target: float, default_hard: float) -> Limits:
    """The seam sub-gate's target/hard, or sane defaults on a gauge double."""
    sub = getattr(gate, which, None)
    if sub is not None and hasattr(sub, "target") and hasattr(sub, "hard"):
        return Limits(target=Ratio(sub.target), hard=Ratio(sub.hard))
    return Limits(target=Ratio(default_target), hard=Ratio(default_hard))


def _subgate_warmth(gate: _GaugeSurface, which: str) -> Callable[[], bool]:
    """The sub-gate's sample-readiness door, or always-warm on a seam double.

    Discovered structurally, like ``_subgate_limits``, so ``FakeResourceGauge`` keeps
    working; memory has no readiness door, which is why memory is never cold.
    """
    sub = getattr(gate, which, None)
    if sub is not None and hasattr(sub, "is_warm"):
        return cast("Callable[[], bool]", sub.is_warm)
    return lambda: True


def build_admission_gate(
    gate: _GaugeSurface,
    policy: AdmissionPolicy | None = None,
    budget: TaskRamBudget | None = None,
) -> AdmissionGate:
    """The kernel gate for one crawl, adapting the seam's ResourceGate.

    With no policy, a conservative one is derived (2-process browser pool, default
    doc workers) so tests and minimal deployments stay safe."""
    sizing = budget or TaskRamBudget(doc_workers=doc_worker_count())
    if policy is None:
        stats = read_memory_stats()
        limit = stats.total_bytes or (4 * 1024 * 1024 * 1024)
        policy = build_admission_policy(
            limit,
            pool_size=2,
            max_concurrent_pages=3,
            budget=sizing,
        )
    sensing = Sensing(
        {
            ResourceId.MEMORY: SensorBinding(
                _subgate_limits(gate, "memory", 0.85, 0.90),
                _SeamGauge(gate.memory_ratio, _subgate_warmth(gate, "memory")),
            ),
            ResourceId.CPU: SensorBinding(
                _subgate_limits(gate, "cpu", 0.90, 0.95),
                _SeamGauge(gate.cpu_ratio, _subgate_warmth(gate, "cpu")),
            ),
        }
    )
    lanes = kernel_lane_specs(policy, sizing)
    # A ramp pre-warmed to 16x the widest ceiling keeps the unsaturated band
    # granting fully (seam parity); saturation pacing comes from free slots.
    warm = 16 * max(policy.max_http_concurrency, policy.max_browser_concurrency)
    pacing = PacingPolicy(
        ramp_floor=Count(warm),
        ramp_max=Count(warm),
        ramp_multiplier=Multiplier(1.10),
        floor_fraction=FloorDivisor(4),
        initial_ramp=Count(warm),
    )
    # The budget covers a fully-saturated box, so the kernel's memory term never
    # binds below the RAM-derived ceilings (which already encode capacity).
    fully_loaded = (
        policy.max_http_concurrency * sizing.http_task_bytes
        + policy.max_browser_concurrency * sizing.browser_task_bytes
    )
    return AdmissionGate(
        pacing=pacing,
        lanes=lanes,
        sensing=sensing,
        clock=_MonotonicClock(),
        signal=_seam_signal(),
        memory_budget=Bytes(max(fully_loaded, 1)),
    )


@asynccontextmanager
async def kernel_admit(
    governor: ResourceGovernor, want_http: int, want_browser: int
) -> AsyncGenerator[tuple[int, int]]:
    """Hold the admission lease across the caller's work.

    A refused want propagates its ``AdmissionRefused``: the zero-grant this door
    used to yield is the state ``Granted`` calls unconstructible (#1791).
    """
    want = Want.of(general=Count(want_http), heavy=Count(want_browser))
    async with AsyncExitStack() as stack:
        granted = await stack.enter_async_context(governor.admit(want))
        yield (
            granted.allocation.for_lane(LaneId.GENERAL).value,
            granted.allocation.for_lane(LaneId.HEAVY).value,
        )
