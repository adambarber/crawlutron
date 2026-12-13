"""A ranker reads the whole queue: the head window is the FIFO fast path only.

A windowed load carries ``BATCH_SIZE`` rows, so ranking it ranks the head of a
queue that may hold thousands. The runner loads whole for a ranker; the pop refuses.
"""

from __future__ import annotations

import asyncio

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.json_value import JsonValue
from crawlutron.service import job_runner
from crawlutron.service.job_frontier import BATCH_SIZE, pop_frontier
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, JobStore
from crawlutron.storage.safe_db import StorageBusy, allow_on_loop
from tests._job_harnesses import make_job_store
from tests._policy_factories import canonical

ROOT = "https://example.test/root"
#: Room for depth 1 and an unbounded page cap, so the queue bound is the window.
POLICY: dict[str, JsonValue] = {"limits": {"max_depth": 2, "max_pages": 0, "respect_robots": False}}
#: A queue longer than one batch: the ranker must reach past this head.
_DEPTH = BATCH_SIZE + 4
#: The two rows a ranker prefers, from the far tail of the queue.
_TAIL = (_DEPTH - 2, _DEPTH - 1)


def _ranked(entry: FrontierEntry) -> float:
    """The ranker under test: the entry's persisted priority."""
    return entry.priority


def _ranked_job(store: JobStore) -> CrawlJobState:
    """A job whose queue is longer than a batch, with two tail rows ranked highest."""
    with allow_on_loop():
        job = store.create(ROOT, POLICY)
        for index in range(_DEPTH):
            priority = 999.0 if index in _TAIL else 0.0
            url = canonical(f"{ROOT}/page-{index}")
            job.frontier.append(FrontierEntry(url=url, depth=1, priority=priority))
        store.save(job)
    return job


class _RecordingEngine:
    """Engine stand-in that records each batch's URLs and fails with a storage error."""

    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    async def __call__(self, payload, *, settings, shutdown_event):
        self.batches.append(list(payload.urls or []))
        raise StorageBusy("database is locked")


def test_a_ranker_refuses_a_head_window(tmp_path) -> None:
    """Ranking a window is refused: the head is not the queue.

    Killer mutant: drop the guard, so a windowed state ranks its 8 rows and the
    tail rows a ranker would pick are never seen.
    """
    store = make_job_store(tmp_path)
    job = _ranked_job(store)
    try:
        with allow_on_loop():
            windowed = store.reload_state(job.job_id, frontier_limit=BATCH_SIZE)
    finally:
        store.close()
    assert windowed is not None and windowed.frontier_windowed is True

    with pytest.raises(ValueError, match="head window"):
        pop_frontier(windowed, priority=_ranked)


def test_a_ranker_over_the_whole_queue_takes_the_ranked_tail(tmp_path) -> None:
    """A whole load ranks the queue, not the head; the two tail rows come first."""
    store = make_job_store(tmp_path)
    job = _ranked_job(store)
    try:
        with allow_on_loop():
            whole = store.reload_state(job.job_id)
    finally:
        store.close()
    assert whole is not None and whole.frontier_windowed is False

    batch = pop_frontier(whole, priority=_ranked)

    assert [entry.url for entry in batch[: len(_TAIL)]] == [
        canonical(f"{ROOT}/page-{index}") for index in _TAIL
    ], "the ranker did not put the ranked tail first"


def test_a_windowed_pop_without_a_ranker_still_takes_the_head(tmp_path) -> None:
    """The control: FIFO over a window takes the head and never ranks."""
    store = make_job_store(tmp_path)
    job = _ranked_job(store)
    try:
        with allow_on_loop():
            windowed = store.reload_state(job.job_id, frontier_limit=BATCH_SIZE)
    finally:
        store.close()
    assert windowed is not None

    batch = pop_frontier(windowed)

    assert len(batch) == BATCH_SIZE, "the window did not serve one batch"
    assert batch[0].url == canonical(ROOT), "the window did not start at the head"


async def test_run_job_with_a_ranker_pops_past_the_window(tmp_path) -> None:
    """A ranker handed to ``run_job`` sees the tail rows a window would hide."""
    store = make_job_store(tmp_path)
    job = _ranked_job(store)
    engine = _RecordingEngine()
    job_runner.install_execute_crawl(engine)
    try:
        await job_runner.run_job(
            job.job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event(), priority=_ranked
        )
    finally:
        job_runner.reset_execute_crawl()
        store.close()

    assert engine.batches, "the runner never reached the engine"
    first = set(engine.batches[0])
    ranked = {canonical(f"{ROOT}/page-{index}").raw for index in _TAIL}
    assert ranked <= first, "the runner ranked only the head window"
