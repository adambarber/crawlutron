"""The frontier ceiling bounds the queue, not the head window a tick loads.

A batch reload carries eight rows and a count; the ceiling has to read the count,
or the batch path admits a fresh page of links every tick and retires the cap.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

import pytest

from crawlutron.admission.admission import JobAdmissionContext, admit_job_links
from crawlutron.admission.admission_scope import LinkCandidate
from crawlutron.admission.policy import PolicyTier, read_policy
from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.service.job_frontier import BATCH_SIZE
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, JobStore
from crawlutron.storage.safe_db import allow_on_loop
from crawlutron.vocabulary.limits import MAX_FRONTIER_ENTRIES
from tests._job_store_doubles import make_job_store
from tests._policy_factories import canonical

#: A queue one row past the ceiling: the exact state the review measured.
_OVER = MAX_FRONTIER_ENTRIES + 1
#: The policy under test: an unbounded page cap, so the ceiling is the only bound.
_UNBOUNDED = CrawlPolicy(limits=CrawlPolicyLimits(max_depth=2, max_pages=0, respect_robots=False))


def _context() -> JobAdmissionContext:
    """The production admission context for an unbounded page cap."""
    settings = CrawlerSettings.from_mapping({})
    return JobAdmissionContext.create(read_policy(_UNBOUNDED), PolicyTier.model_defaults(), settings)


@contextmanager
def _seeded(tmp_path, count: int = _OVER) -> Generator[tuple[JobStore, CrawlJobState], None, None]:
    """A job whose frontier table already holds ``count`` rows; the store closes after."""
    store = make_job_store(tmp_path)
    with allow_on_loop():
        job = store.create("https://example.test/root", _UNBOUNDED)
        job.frontier.extend(
            FrontierEntry(url=canonical(f"https://example.test/backlog-{i}"), depth=1)
            for i in range(count - 1)
        )
        store.save(job)
    try:
        yield store, job
    finally:
        store.close()


def _candidate() -> list[LinkCandidate]:
    """One root-level link, offered to the gate as the root page's discovery."""
    return ["https://example.test/late"]


async def _admit(store: JobStore, job: CrawlJobState, *, frontier_limit: int | None):
    """One discovery pass over a load; returns (outcome, the loaded state)."""
    loaded = await store.areload_state(job.job_id, frontier_limit=frontier_limit)
    assert loaded is not None
    outcome = await admit_job_links(loaded, _candidate(), source_depth=0, context=_context(), known=set())
    return outcome, loaded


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
    assert loaded.stats["cap_frontier"] == 1, "the persisted cap_frontier counter did not fire"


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
