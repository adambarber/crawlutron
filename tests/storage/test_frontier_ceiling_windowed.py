"""The frontier ceiling bounds the queue, not the head window a tick loads.

A batch reload carries eight rows and a count; the ceiling has to read the count,
or the batch path admits a fresh page of links every tick and retires the cap.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace

import pytest

from crawlutron.admission.admission import JobAdmissionContext, admit_job_links
from crawlutron.admission.admission_scope import LinkCandidate
from crawlutron.admission.policy import PolicyTier, read_policy
from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.service.job_frontier import BATCH_SIZE, pop_frontier
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, JobStore
from crawlutron.storage.safe_db import allow_on_loop
from crawlutron.vocabulary.limits import MAX_FRONTIER_ENTRIES
from tests._job_store_doubles import make_job_store
from tests._policy_factories import canonical

#: A queue one row past the ceiling: the exact state the review measured.
_OVER = MAX_FRONTIER_ENTRIES + 1
#: A queue the ceiling has room for: the multi-pass probe starts here.
_QUIET = MAX_FRONTIER_ENTRIES // 2
#: The links each pass offers, so eight passes offer twice what the ceiling allows.
_PAGE = 250
#: The policy under test: an unbounded page cap, so the ceiling is the only bound.
_UNBOUNDED = CrawlPolicy(limits=CrawlPolicyLimits(max_depth=2, max_pages=0, respect_robots=False))


def _context() -> JobAdmissionContext:
    """The production admission context for an unbounded page cap."""
    settings = CrawlerSettings.from_mapping({})
    return JobAdmissionContext.create(read_policy(_UNBOUNDED), PolicyTier.model_defaults(), settings)


def _job_in(store: JobStore, count: int, *, policy: CrawlPolicy = _UNBOUNDED) -> CrawlJobState:
    """Create a job whose frontier table already holds ``count`` rows."""
    job = store.create("https://example.test/root", policy)
    job.frontier.extend(
        FrontierEntry(url=canonical(f"https://example.test/backlog-{i}"), depth=1) for i in range(count - 1)
    )
    store.save(job)
    return job


@contextmanager
def _seeded(tmp_path, count: int = _OVER) -> Generator[tuple[JobStore, CrawlJobState], None, None]:
    """A job whose frontier table already holds ``count`` rows; the store closes after."""
    store = make_job_store(tmp_path)
    with allow_on_loop():
        job = _job_in(store, count)
    try:
        yield store, job
    finally:
        store.close()


def _candidate(count: int = 1, *, tag: str = "late") -> list[LinkCandidate]:
    """Root-level links, offered to the gate as one page's discovery.

    Plain strings: ``LinkCandidate`` admits ``str``, and a ``NormalizedUrl`` here
    is dropped by the candidate stream before the gate ever sees it.
    """
    return [f"https://example.test/{tag}-{index}" for index in range(count)]


async def _admit(store: JobStore, job: CrawlJobState, *, frontier_limit: int | None):
    """One discovery pass over a load; returns (outcome, the loaded state)."""
    loaded = await store.areload_state(job.job_id, frontier_limit=frontier_limit)
    assert loaded is not None
    outcome = await admit_job_links(loaded, _candidate(), source_depth=0, context=_context(), known=set())
    return outcome, loaded


async def _eight_passes(store: JobStore, job: CrawlJobState, *, frontier_limit: int | None) -> int:
    """One load, eight discovery passes on it; the accepted sum.

    This is the runner's shape: ``absorb_batch`` reads once and gates eight times,
    so a depth recounted per pass would see the same list it appended to.
    """
    loaded = await store.areload_state(job.job_id, frontier_limit=frontier_limit)
    assert loaded is not None
    accepted = 0
    for index in range(8):
        outcome = await admit_job_links(
            loaded, _candidate(_PAGE, tag=f"page{index}"), source_depth=0, context=_context(), known=set()
        )
        accepted += outcome.accepted
        with allow_on_loop():
            store.save(loaded)
    return accepted


async def test_a_windowed_load_refuses_discovery_at_the_queue_ceiling(tmp_path):
    """One row past the ceiling: discovery is refused and the counter fires.

    Killer mutant: reading ``len(frontier)`` in the ceiling gate, which is the
    window (eight rows) and admits the link on a queue already 2 001 deep.
    """
    with _seeded(tmp_path) as (store, job):
        outcome, loaded = await _admit(store, job, frontier_limit=BATCH_SIZE)

    assert loaded.frontier_extra() == _OVER - BATCH_SIZE, "the window did not carry the depth"
    assert outcome.accepted == 0, "the windowed gate admitted discovery past the ceiling"
    assert outcome.cap_truncated is True, "the ceiling did not report a truncation"
    assert loaded.stats["cap_frontier"] == 1, "the in-memory cap_frontier counter did not fire"


async def test_the_whole_load_and_the_window_reach_the_same_verdict(tmp_path):
    """Parity: the same queue refuses identically whether loaded whole or windowed.

    A control for the row above, so a green windowed verdict cannot come from the
    ceiling having been moved rather than from the depth being read.
    """
    with _seeded(tmp_path) as (store, job):
        whole, _ = await _admit(store, job, frontier_limit=None)
        windowed, _ = await _admit(store, job, frontier_limit=BATCH_SIZE)

    assert (whole.accepted, whole.cap_truncated) == (windowed.accepted, windowed.cap_truncated)
    assert whole.cap_truncated is True


async def test_eight_passes_admit_no_more_than_the_whole_load(tmp_path):
    """Eight passes over a window: the offset is captured once, never recounted.

    Killer mutant: recounting ``total - len(frontier)`` per pass — measured 1 992
    accepted against the whole load's 1 000.
    """
    with _seeded(tmp_path, _QUIET) as (store, job):
        whole = await _eight_passes(store, job, frontier_limit=None)
    with _seeded(tmp_path / "window", _QUIET) as (store, job):
        windowed = await _eight_passes(store, job, frontier_limit=BATCH_SIZE)

    assert windowed == whole, "the windowed passes admitted a different queue than one whole load"
    assert windowed <= MAX_FRONTIER_ENTRIES - _QUIET, "the passes admitted past the ceiling"


async def test_a_post_pop_window_still_matches_the_whole_load(tmp_path):
    """Parity survives a pop: the offset is a load-time fact, not a live recount.

    A popped window reads its depth as the offset alone; the whole load reads the
    shortened list. Both must land on the same verdict at the same queue.
    """
    with _seeded(tmp_path, _OVER) as (store, job):
        loaded = await store.areload_state(job.job_id, frontier_limit=BATCH_SIZE)
        assert loaded is not None and len(pop_frontier(loaded)) == BATCH_SIZE
        seen = await admit_job_links(loaded, _candidate(), source_depth=0, context=_context(), known=set())
        with allow_on_loop():
            store.save(loaded)
        whole = await _admit(store, job, frontier_limit=None)

    assert (seen.accepted, seen.cap_truncated) == (whole[0].accepted, whole[0].cap_truncated)


@pytest.mark.parametrize("count", [MAX_FRONTIER_ENTRIES - 1])
async def test_a_windowed_load_under_the_ceiling_still_admits(tmp_path, count):
    """Quiet control: one row under the ceiling, the windowed gate admits.

    Without this the row above is satisfied by a gate that refuses everything.
    """
    with _seeded(tmp_path, count) as (store, job):
        outcome, _loaded = await _admit(store, job, frontier_limit=BATCH_SIZE)

    assert outcome.accepted == 1
    assert outcome.cap_truncated is False


def test_the_depth_is_the_table_count_not_the_window(tmp_path):
    """``frontier_total`` is the table's count at the read, so the depth is the queue."""
    with _seeded(tmp_path) as (store, job):
        loaded = store.reload_state(job.job_id, frontier_limit=BATCH_SIZE)

    assert loaded is not None
    assert (loaded.frontier_total, len(loaded.frontier)) == (_OVER, BATCH_SIZE)


def test_a_whole_load_reports_no_extra_rows(tmp_path):
    """A whole read's list IS the queue, so the gate's offset is zero."""
    with _seeded(tmp_path) as (store, job):
        loaded = store.reload_state(job.job_id)

    assert loaded is not None
    assert (loaded.frontier_windowed, loaded.frontier_extra()) == (False, 0)


async def _drain(store: JobStore, job: CrawlJobState, *, frontier_limit: int | None) -> tuple[int, int]:
    """Pop until the queue is empty; returns (pages popped, the call the cap fired on).

    Mirrors the runner's reattach: the read carries the row and the queue window,
    while the visited set and its mark stay with the in-memory job across ticks.
    """
    pages = 0
    fired = 0
    for call in range(1, 5):
        loaded = await store.areload_state(job.job_id, frontier_limit=frontier_limit)
        assert loaded is not None
        loaded = replace(loaded, visited=job.visited, visited_mark=job.visited_mark)
        popped = pop_frontier(loaded)
        loaded.visited.update({entry.url: None for entry in popped})
        job = loaded
        pages += len(popped)
        fired = fired or (call if loaded.stats["cap_truncated"] and not fired else 0)
        with allow_on_loop():
            store.save(loaded)
        if not popped:
            return pages, fired
    raise AssertionError("the capped queue did not drain in four calls")


async def test_the_truncation_drop_lags_one_tick_on_a_window_and_self_heals(tmp_path):
    """A capped queue drains identically; the window drops the residue one call later.

    ``truncating`` reads ``len(frontier)``, the head on a window; the page count is
    unchanged, so nothing is over-admitted and a cancel loses only the counter.
    """
    capped = CrawlPolicy(limits=CrawlPolicyLimits(max_depth=2, max_pages=BATCH_SIZE, respect_robots=False))
    store = make_job_store(tmp_path)
    with allow_on_loop():
        whole_job = _job_in(store, 2 * BATCH_SIZE, policy=capped)
        windowed_job = _job_in(store, 2 * BATCH_SIZE, policy=capped)
    try:
        whole = await _drain(store, whole_job, frontier_limit=None)
        windowed = await _drain(store, windowed_job, frontier_limit=BATCH_SIZE)
        with allow_on_loop():
            left = [await store.areload_state(job.job_id) for job in (whole_job, windowed_job)]
    finally:
        store.close()

    assert [page_count for page_count, _ in (whole, windowed)] == [BATCH_SIZE] * 2, "the cap leaked pages"
    assert [call for _, call in (whole, windowed)] == [1, 2], "the window did not lag the drop by one call"
    assert all(job is not None and job.frontier == [] for job in left), "the capped queue never drained"
