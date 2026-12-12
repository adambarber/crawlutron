"""Robots batch admission is bounded per chunk without discarding a decision (#1161).

A slow origin costs its own answer, the chunk deadline finishes inside the effect
reaper, and a deadline artifact is never recorded as a robots denial.
"""

import asyncio
from dataclasses import replace

import pytest

from crawlutron.admission.admission_links import gather_robots_decisions
from crawlutron.admission.admission_scope import chunk_deadline_seconds, effect_deadline_seconds
from crawlutron.orchestration.admission_stall import NO_PROGRESS_STALL_SECONDS
from crawlutron.orchestration.recursive import MAX_TRANSIENT_REQUEUES, admit_recursive_batch
from crawlutron.runtime.metrics import get_metrics
from crawlutron.service.effects import EffectContainer
from crawlutron.vocabulary.limits import (
    SYNC_CRAWL_EFFECT_FLOOR_SECONDS,
    SYNC_CRAWL_EFFECT_MIN_SECONDS,
)
from tests._admission_runs import minimum_admission_run
from tests._policy_factories import admit, canonical
from tests._recursive_harnesses import make_crawl_task
from tests._result_builders import Spill
from tests._timing_harnesses import HANG_GUARD_SECONDS


async def test_one_slow_origin_keeps_the_completed_decisions():
    """49 fast origins plus one wedged one: the wedged URL alone is degraded.

    The deadline is a fail-closed for the checks still pending -- never a
    discard of the checks that already answered.
    """
    urls = [canonical(f"http://fast{i}.example/") for i in range(49)] + [canonical("http://slow.example/")]

    async def allows(url):
        if url.host == "slow.example":
            # A genuinely-blocking check (not asyncio.sleep, which the suite
            # zeroes out by default): it is still pending when the deadline fires.
            await asyncio.Event().wait()
        return True

    decisions = await asyncio.wait_for(
        gather_robots_decisions(urls, allows, timeout_seconds=0.2, deadline_slack_seconds=0.05),
        timeout=HANG_GUARD_SECONDS,
    )

    # Content mix, not length: the pre-fix code also returned 50 rows, all failed.
    assert len(decisions) == 50
    assert decisions[49] == (False, None, True)
    assert decisions[:49] == [(True, None, False)] * 49


async def test_link_admission_hung_robots_is_a_deadline_artifact_not_a_block(caplog):
    """Link admission names a deadline artifact apart from a robots refusal.

    A hung check was never answered, so it is neither accepted nor counted
    blocked: it is a timeout the caller may meet again.
    """
    links = [f"http://stuck{i}.example/page" for i in range(2)]

    async def allows(url):
        await asyncio.Event().wait()
        return True

    outcome = await asyncio.wait_for(
        admit(
            links,
            frontier=[],
            max_pages=10,
            robots_allows=allows,
            robots_timeout_seconds=0.05,
            robots_deadline_slack_seconds=0.05,
        ),
        timeout=HANG_GUARD_SECONDS,
    )

    assert (outcome.accepted, outcome.robots_blocked, outcome.robots_timed_out) == (0, 0, 2)
    # The count's one production reader: reported, never a silent drop.
    assert "robots_admission_degraded" in caplog.text


async def test_a_hung_crawl_delay_read_is_bounded_by_the_chunk_deadline():
    """The crawl-delay read rides the bounded gather, never a second await.

    A crawl-delay fetch on a cache miss is a full robots request: left outside
    the chunk deadline it is the same unbounded wait inside one admit.
    """
    links = ["http://delay.example/page"]

    async def allows(url):
        return True

    async def delayed(url):
        await asyncio.Event().wait()
        return 1.0

    outcome = await asyncio.wait_for(
        admit(
            links,
            frontier=[],
            max_pages=10,
            robots_allows=allows,
            robots_crawl_delay=delayed,
            robots_timeout_seconds=0.05,
            robots_deadline_slack_seconds=0.05,
        ),
        timeout=HANG_GUARD_SECONDS,
    )

    assert (outcome.accepted, outcome.robots_blocked, outcome.robots_timed_out) == (0, 0, 1)


async def test_the_crawl_delay_read_by_the_gather_is_committed():
    """One read: the delay the bounded gather fetched is the delay committed."""
    committed: dict[str, float] = {}
    reads: list[str] = []

    async def delayed(url):
        reads.append(url.raw)
        return 1.5

    async def allows(url):
        return True

    outcome = await admit(
        ["http://delay.example/page"],
        frontier=[],
        max_pages=10,
        robots_allows=allows,
        robots_crawl_delay=delayed,
        commit_crawl_delay=lambda site, delay: committed.setdefault(site, delay),
        robots_timeout_seconds=30.0,
    )

    assert reads == ["http://delay.example/page"]
    assert committed == {"delay.example": 1.5}
    assert outcome.accepted == 1


async def test_a_degraded_robots_decision_is_requeued_not_marked_visited():
    """A deadline artifact is retried, not skipped for the crawl (#1161).

    The first pass times out; the URL must come back through the transient door
    and be admitted on a later pass instead of being spilled as a denial.
    """
    attempts = {"count": 0}

    async def allows(url):
        attempts["count"] += 1
        if attempts["count"] == 1:
            await asyncio.Event().wait()
        return True

    async def refused(job):
        raise AssertionError("a deadline artifact was reported as a robots denial")

    task = make_crawl_task(0, "degraded")
    run, state, _ = minimum_admission_run([task], http_quota=8, browser_quota=0)
    run = replace(
        run,
        respect_robots=True,
        robots_allows=allows,
        robots_disallowed=refused,
        robots_timeout_seconds=0.05,
        robots_deadline_slack_seconds=0.05,
    )
    # The wrapper hang is a defect this row must name, not spend 120s on.
    first = await asyncio.wait_for(
        admit_recursive_batch(run, state, get_metrics()),
        timeout=HANG_GUARD_SECONDS,
    )

    assert first == []
    assert task.normalized_url not in state.visited, "a timeout was marked visited for the crawl"
    assert [job for _, job in state.frontier] == [task]

    second = await admit_recursive_batch(run, state, get_metrics())
    assert [job for _, job in second] == [task]
    assert attempts["count"] == 2


async def test_an_exhausted_degraded_retry_is_reported_as_a_stall_not_a_denial():
    """The retry cap is the bound: the last pass names a stall, never a robots denial."""

    async def allows(url):
        await asyncio.Event().wait()
        return True

    task = make_crawl_task(0, "wedged")
    spill = Spill()
    run, state, _ = minimum_admission_run([task], http_quota=8, browser_quota=0)
    run = replace(
        run,
        respect_robots=True,
        robots_allows=allows,
        spill=spill,
        robots_timeout_seconds=0.05,
        robots_deadline_slack_seconds=0.05,
    )
    state.transient_requeues[task.normalized_url] = MAX_TRANSIENT_REQUEUES

    batch = await asyncio.wait_for(
        admit_recursive_batch(run, state, get_metrics()),
        timeout=HANG_GUARD_SECONDS,
    )

    assert batch == []
    assert not state.frontier
    assert spill.writes[0].classification == "admission_stalled"


async def test_the_robots_pass_finishes_inside_the_effect_reaper(monkeypatch):
    """The pass budget caps the whole admit, not one chunk: a spent budget degrades at once."""
    monkeypatch.setattr("crawlutron.admission.admission_scope.effect_deadline_seconds", lambda _timeout: 0.0)
    urls = [canonical(f"http://slow{i}.example/") for i in range(3)]

    async def allows(url):
        await asyncio.Event().wait()
        return True

    decisions = await asyncio.wait_for(
        gather_robots_decisions(urls, allows, timeout_seconds=30.0),
        timeout=HANG_GUARD_SECONDS,
    )

    assert decisions == [(False, None, True)] * 3


def test_the_pass_budget_is_the_reaper_band():
    """The default band finishes inside the stall bound; an extreme timeout is not capped.

    Deliberate: capping under 60s would abort legitimately-progressing long passes
    at large timeouts, so only the default band's claim is pinned.
    """
    assert effect_deadline_seconds(30.0) == 35.0
    assert effect_deadline_seconds(30.0) < NO_PROGRESS_STALL_SECONDS
    assert effect_deadline_seconds(120.0) == 125.0


@pytest.mark.parametrize("timeout_seconds", [1.0, 30.0, 120.0])
def test_the_chunk_deadline_finishes_inside_the_effect_reaper(timeout_seconds):
    """Two-sided band: past the per-check timeout, strictly before the reaper.

    A one-sided bound passes at equality, which is exactly the defect this pins.
    """
    chunk = chunk_deadline_seconds(timeout_seconds)
    reaper = EffectContainer.derive_timeout(
        caller_timeout_seconds=timeout_seconds,
        floor_seconds=SYNC_CRAWL_EFFECT_FLOOR_SECONDS,
        min_seconds=SYNC_CRAWL_EFFECT_MIN_SECONDS,
    )
    assert timeout_seconds < chunk < reaper
