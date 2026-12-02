"""The zero-admission dispatch pass must yield, not hot-spin the gates (#526).

A saturated kernel admit never returns (0,0) -- it parks inside or grants a
floor, so the empty-pass is a robots-filtered batch, and it must still yield."""

from __future__ import annotations

import asyncio
from dataclasses import replace

from crawlutron.orchestration.admission_stall import AdmissionStallGuard, BatchStages, crawl_batches
from crawlutron.orchestration.recursive import (
    admit_recursive_batch,
    commit_recursive_results,
    crawl_recursive_batch,
)
from crawlutron.runtime.metrics import get_metrics
from crawlutron.runtime.pressure_sizing import build_admission_gate
from crawlutron_admit.sensing.pressure_gates import ResourceGate
from tests._admission_runs import minimum_admission_run
from tests._recursive_harnesses import _allowed_url as _allows
from tests._recursive_harnesses import drive_recursive_crawl, make_crawl_task
from tests._result_builders import engine_result


class _ZeroGate(ResourceGate):
    """A real ResourceGate reporting zero use, wired to the kernel gate.

    Stays a genuine ``ResourceGate`` subclass: the sanctioned double the
    doubles-inventory docstring flags explicitly, not a duck."""

    def memory_ratio(self) -> float:
        return 0.0

    def cpu_ratio(self) -> float:
        return 0.0

    def batch_scale_factor(self) -> float:
        return 1.0


async def _refuse_all(url):
    return False


async def _refused_result(job):
    return engine_result(job.normalized_url, "robots_disallowed", status="skipped")


async def _oversized_admit(_run, _state, _metrics):
    return []


async def _unreachable_crawl(_run, _allowed):
    raise AssertionError("crawl_batch must not run on an empty OVERSIZE pass")


async def _unreachable_commit(_run, _state, _allowed, _results):
    raise AssertionError("commit_batch must not run on an empty OVERSIZE pass")


async def test_sustained_oversize_admission_backs_off_not_hot_spins(monkeypatch):
    """Sustained OVERSIZE lets the empty pass back off, not hot-poll, yet the
    stall guard is still the terminal path. A sleep(0) hot-loop never reaches
    the guard (zero clock progress per pass) and is stopped only by the bound."""
    simulated = {"now": 0.0}

    def clock() -> float:
        return simulated["now"]

    delays: list[float] = []
    real_sleep = asyncio.sleep

    async def clocked_sleep(delay=None):
        d = 0.0 if delay is None else delay
        delays.append(d)
        simulated["now"] += d
        if d == 0.0:
            await real_sleep(0)
        return None

    monkeypatch.setattr("crawlutron.orchestration.admission_stall.asyncio.sleep", clocked_sleep)
    jobs = [make_crawl_task(0, "oversized-a"), make_crawl_task(1, "oversized-a")]
    base_run, state, _ = minimum_admission_run(jobs, http_quota=8, browser_quota=0)
    guard = AdmissionStallGuard(clock=clock, no_progress_seconds=1.0)
    stages = BatchStages(_oversized_admit, _unreachable_crawl, _unreachable_commit)
    await asyncio.wait_for(
        crawl_batches(base_run, state, guard, asyncio.Event(), get_metrics(), 50, stages),
        timeout=2.0,
    )
    assert delays, "the empty pass never slept"
    assert all(d > 0.0 for d in delays), f"empty pass hot-polled with sleep(0): {delays}"


async def test_zero_admission_pass_yields_instead_of_hot_spinning(monkeypatch):
    """An empty pass (robots-filtered, not a (0,0) admission) yields to the loop.

    Until the stall deadline fires the loop owes the event loop a bounded backoff
    per empty pass instead of hot gate-sampling (#526)."""
    delays: list[float] = []
    real_sleep = asyncio.sleep

    async def sleep_spy(delay=None):
        delays.append(delay)
        return await real_sleep(delay)

    monkeypatch.setattr("crawlutron.orchestration.admission_stall.asyncio.sleep", sleep_spy)
    jobs = [make_crawl_task(0, "a"), make_crawl_task(1, "a")]
    base_run, state, _ = minimum_admission_run(jobs, http_quota=8, browser_quota=0)
    run = replace(
        base_run,
        respect_robots=True,
        robots_allows=_refuse_all,
        robots_disallowed=_refused_result,
        admission=build_admission_gate(_ZeroGate()),
    )
    guard = AdmissionStallGuard(clock=lambda: 0.0, no_progress_seconds=60.0)
    stages = BatchStages(admit_recursive_batch, crawl_recursive_batch, commit_recursive_results)
    await crawl_batches(run, state, guard, asyncio.Event(), get_metrics(), 50, stages)
    assert delays, f"the empty pass never yielded to the loop: {delays}"


async def test_saturated_admission_makes_floor_progress_and_terminates() -> None:
    """A saturated gate is transient: the loop makes floor progress, never stalls.

    The kernel used to raise OVERSIZE here, so a saturated box dispatched nothing and
    every URL was reported stalled -- transient pressure wearing a terminal verdict.
    """

    fetched: list[str] = []

    async def worker(job):
        fetched.append(job.normalized_url.raw)
        return engine_result(job.normalized_url, "rendered")

    jobs = [make_crawl_task(0, "a"), make_crawl_task(1, "a")]
    saturated = ResourceGate(memory_ratio=lambda: 0.99, cpu_ratio=lambda: 0.99)
    # A constant clock with a 0s bound trips on the first EMPTY pass; the wait_for only
    # defends a re-introduced infinite loop from hanging this suite.
    result = await asyncio.wait_for(
        drive_recursive_crawl(
            jobs,
            worker,
            allows=_allows,
            resource_gate=saturated,
            stall_guard=AdmissionStallGuard(clock=lambda: 0.0, no_progress_seconds=0.0),
        ),
        timeout=0.5,
    )

    # Mutant: restoring the terminal OVERSIZE path stalls both slots and dispatches none;
    # granting the whole batch at scale 0 hot-dispatches instead of one floor unit at a time.
    assert len(fetched) == 2, fetched
    assert {i: r.status for i, r in result.spill.writes.items()} == {0: "success", 1: "success"}
    assert {r.classification for r in result.spill.writes.values()} == {"rendered"}
