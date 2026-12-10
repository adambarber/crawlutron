"""Runner transit for the persisted frontier priority.

The pop door takes a caller ranker, an in-flight score survives the requeue and
a pause/reload, and the read-path merge folds keep every score.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

import pytest

from crawlutron.admission.admission import JobAdmissionContext
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.service import job_runner
from crawlutron.service.job_batch import absorb_batch
from crawlutron.service.job_frontier import BATCH_SIZE, pop_frontier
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


def _refusals(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.getMessage() == "ranker_refused"]


#: One refused return per shape: non-finite floats, a non-number, a bool and an
#: int beyond float's range. Every one must leave the pop in FIFO order.
_REFUSED_SCORES = [
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="infinity"),
    pytest.param(float("-inf"), id="negative-infinity"),
    pytest.param(None, id="none"),
    pytest.param("0.5", id="text"),
    pytest.param(True, id="bool"),
    pytest.param(10**400, id="int-beyond-float"),
]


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


@pytest.mark.parametrize("refused", _REFUSED_SCORES)
def test_a_refused_ranker_score_degrades_that_pop_to_fifo(refused, caplog):
    """A broken heuristic must not kill the pop or scramble it: FIFO plus one event."""
    job = CrawlJobState(job_id="refused", policy=CrawlPolicy())
    first = _scored("https://example.test/first", 0.1)
    second = _scored("https://example.test/second", 0.2)
    last = _scored("https://example.test/last", 0.9)
    job.frontier = [first, second, last]

    def ranker(entry: FrontierEntry):
        return refused if entry.url == last.url else entry.priority

    with caplog.at_level(logging.WARNING, logger="crawlutron.focus"):
        popped = pop_frontier(job, priority=ranker)

    assert [entry.url for entry in popped] == [first.url, second.url, last.url]
    assert len(_refusals(caplog)) == 1


def test_a_raising_ranker_escapes_the_pop_unmasked():
    """A caller-supplied callable that raises is a programmer error, not a fallback."""
    job = CrawlJobState(job_id="raising", policy=CrawlPolicy())
    job.frontier = [_scored("https://example.test/a", 0.1)]

    def broken(_entry: FrontierEntry) -> float:
        raise LookupError("ranker exploded")

    with pytest.raises(LookupError, match="ranker exploded"):
        pop_frontier(job, priority=broken)


async def test_a_raising_ranker_fails_the_job_terminally(tmp_path):
    store = make_job_store(str(tmp_path))
    try:
        job = await store.acreate(_ROOT, CrawlPolicy())
        job.frontier = [_scored("https://example.test/a", 0.1)]
        await store.asave(job)
        job_runner.install_execute_crawl(recording_execute(ScriptedExecute(scripts={}), []))
        try:
            await drive_job(job.job_id, store, priority=_raise_on_rank)
        finally:
            job_runner.reset_execute_crawl()
        failed = await store.aload(job.job_id)
    finally:
        store.close()

    assert failed is not None
    assert failed.status is JobStatus.FAILED
    assert "ranker exploded" in (failed.error or "")


def _raise_on_rank(_entry: FrontierEntry) -> float:
    raise RuntimeError("ranker exploded")


def test_negative_zero_ranks_equal_to_zero_and_keeps_sequence_order(caplog):
    job = CrawlJobState(job_id="negative-zero", policy=CrawlPolicy())
    first = _scored("https://example.test/first", 0.0)
    second = _scored("https://example.test/second", 0.0)
    job.frontier = [first, second]

    with caplog.at_level(logging.WARNING, logger="crawlutron.focus"):
        popped = pop_frontier(job, priority=lambda entry: 0.0 if entry.url == first.url else -0.0)

    assert [entry.url for entry in popped] == [first.url, second.url]
    assert _refusals(caplog) == []


def test_a_refused_ranker_score_is_redacted_in_the_event(caplog):
    """The refused value reaches the event masked: a credential never survives."""

    class HostileScore(float):
        """A float whose repr carries a credential, refused as non-finite."""

        def __repr__(self) -> str:
            return "https://alice:s3cret@example.test/path"

    job = CrawlJobState(job_id="redacted", policy=CrawlPolicy())
    job.frontier = [_scored("https://example.test/a", 0.1)]

    with caplog.at_level(logging.WARNING, logger="crawlutron.focus"):
        pop_frontier(job, priority=lambda _entry: HostileScore("nan"))

    refusals = _refusals(caplog)
    assert len(refusals) == 1
    rendered = vars(refusals[0])["score"]
    assert "s3cret" not in rendered
    assert "[REDACTED]" in rendered


def test_extreme_finite_scores_are_ordered_not_refused(caplog):
    job = CrawlJobState(job_id="extremes", policy=CrawlPolicy())
    low = _scored("https://example.test/low", 0.0)
    high = _scored("https://example.test/high", 0.0)
    subnormal = _scored("https://example.test/subnormal", 0.0)
    job.frontier = [low, high, subnormal]
    extremes = {low.url: -1e308, high.url: 1e308, subnormal.url: 5e-324}

    with caplog.at_level(logging.WARNING, logger="crawlutron.focus"):
        popped = pop_frontier(job, priority=lambda entry: extremes[entry.url])

    assert [entry.url for entry in popped] == [high.url, subnormal.url, low.url]
    assert _refusals(caplog) == []


def test_exactly_equal_scores_keep_sequence_order():
    job = CrawlJobState(job_id="ties", policy=CrawlPolicy())
    entries = [_scored(f"https://example.test/{name}", 0.0) for name in ("a", "b", "c")]
    job.frontier = entries

    popped = pop_frontier(job, priority=lambda _entry: 0.5)

    assert popped == entries


def test_the_fifo_pop_records_truncation_and_drops_the_unpopped_tail():
    """No ranker, page cap binding: the tail is dropped from the queue and reported."""
    job = CrawlJobState(job_id="truncated", policy=CrawlPolicy.model_validate({"limits": {"max_pages": 2}}))
    entries = [_scored(f"https://example.test/{name}", 0.0) for name in ("a", "b", "c")]
    job.frontier = entries

    popped = pop_frontier(job)

    assert popped == entries[:2]
    assert job.frontier == []
    assert job.stats["cap_truncated"] == 1
    removed = [url.raw for url in job.frontier_removed]
    assert removed == [entry.url.raw for entry in (entries[2], *entries[:2])]


def test_the_fifo_pop_decrements_the_persisted_mark_by_the_popped_count():
    """The mark is the persisted prefix: an 8-of-10 pop leaves exactly 2 behind."""
    job = CrawlJobState(job_id="mark", policy=CrawlPolicy())
    entries = [_scored(f"https://example.test/{index}", 0.0) for index in range(10)]
    job.frontier = entries

    popped = pop_frontier(job)

    assert len(popped) == BATCH_SIZE
    assert job.frontier == entries[BATCH_SIZE:]
    assert job.frontier_mark == len(entries) - BATCH_SIZE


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
