"""Runner transit for the persisted frontier priority.

The pop door takes a caller ranker, an in-flight score survives the requeue and
a pause/reload, and the read-path merge folds keep every score.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from crawlutron.admission.admission import JobAdmissionContext
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.service import job_runner
from crawlutron.service.job_batch import absorb_batch
from crawlutron.service.job_frontier import pop_frontier
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, JobStatus
from tests._job_drivers import drive_job, recording_execute
from tests._job_harnesses import ScriptedExecute
from tests._job_store_doubles import make_job_store
from tests._policy_factories import canonical, deployment_tier

_ROOT = "https://example.test/root"


def _scored(url: str, priority: float, *, depth: int = 1) -> FrontierEntry:
    return FrontierEntry(url=canonical(url), depth=depth, priority=priority)


def _scores(entries: Sequence[FrontierEntry]) -> list[tuple[int, float]]:
    return [(entry.depth, entry.priority) for entry in entries]


def test_an_empty_frontier_pops_nothing_under_a_ranker():
    job = CrawlJobState(job_id="empty", policy=CrawlPolicy())

    assert pop_frontier(job, priority=lambda entry: entry.priority) == []


@pytest.mark.parametrize(
    ("ranker", "expected"),
    [
        pytest.param(None, ["low", "high"], id="no-ranker-drains-fifo"),
        pytest.param(lambda entry: entry.priority, ["high", "low"], id="ranker-orders-the-pop"),
    ],
)
async def test_the_runner_pops_the_frontier_in_ranker_order(tmp_path, ranker, expected):
    """The claim loop passes the caller's ranker to the pop; without one it stays FIFO."""
    store = make_job_store(str(tmp_path))
    captured: list[CrawlRequest] = []
    try:
        job = await store.acreate(_ROOT, CrawlPolicy())
        job.frontier = [
            _scored("https://example.test/low", 0.1),
            _scored("https://example.test/high", 0.9),
        ]
        await store.asave(job)
        job_runner.install_execute_crawl(recording_execute(ScriptedExecute(scripts={}), captured))
        try:
            await drive_job(job.job_id, store, priority=ranker)
        finally:
            job_runner.reset_execute_crawl()
    finally:
        store.close()

    assert len(captured) == 1
    assert [url.rsplit("/", 1)[-1] for url in captured[0].urls or ()] == expected


async def test_a_priority_survives_pause_requeue_and_reload(tmp_path):
    """One score rides in_flight -> paused row -> requeue -> table -> resumed row.

    The in_flight fold, the requeue construction and the persisted item each carry
    it; the root entry is folded to depth 0 and keeps its own score.
    """
    store = make_job_store(str(tmp_path))
    try:
        job = await store.acreate(_ROOT, CrawlPolicy())
        retry = _scored("https://example.test/retry", 0.9, depth=2)
        job.frontier = [_scored(_ROOT, 0.7, depth=3)]
        job.in_flight = [retry]
        await store.asave(job)
        assert await store.aset_status(job.job_id, JobStatus.PAUSED, expected=JobStatus.PENDING)

        # A paused row reloads through from_json: the door recovery and resume share.
        paused = await store.aload(job.job_id)
        assert paused is not None
        assert paused.status is JobStatus.PAUSED
        assert _scores(paused.in_flight) == [(2, 0.9)]
        assert _scores(paused.frontier) == [(0, 0.7)]

        context = JobAdmissionContext.create(paused.policy, deployment_tier(), None)
        await absorb_batch(paused, paused.in_flight, {}, context, {retry.url})
        await store.asave(paused)

        resumed = await store.aload(job.job_id)
        assert resumed is not None
        assert sorted(_scores(resumed.frontier)) == [(0, 0.7), (2, 0.9)]
        assert resumed.in_flight == []
    finally:
        store.close()
