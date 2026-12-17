"""#548/#2342: each batch gets one bounded known view from state plus store matches."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.result_record import ProducerEnvelope
from crawlutron.models.taxonomy import Classification
from crawlutron.service import job_runner
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, JobStatus, JobStore
from crawlutron.storage.job_store_collections import JobKind, OrderedUrlSet
from crawlutron.storage.safe_db import allow_on_loop
from safe_url.normalized_url import NormalizedUrl
from tests._policy_factories import canonical


def _make_state(frontier_pages: int = 10) -> CrawlJobState:
    """Build a live unlimited job with a populated frontier."""
    state = CrawlJobState(
        job_id="test-job",
        kind=JobKind.WHOLE_SITE,
        root_url="https://example.com/",
        policy=CrawlPolicy(),
        status=JobStatus.RUNNING,
    )
    state.host_policy = MagicMock()
    state.tier = MagicMock()
    state.policy = MagicMock()
    state.policy.limits = MagicMock(max_pages=0, max_depth=1)  # unlimited
    state.root_url = "https://example.com/"
    state.frontier = [
        FrontierEntry(url=canonical(f"https://example.com/p{i}"), depth=1) for i in range(frontier_pages)
    ]
    state.visited = OrderedUrlSet()
    state.visited_mark = 0
    state.in_flight = []
    state.transient_retries = {}
    state.results = []
    state.stats = {}
    return state


def _make_engine_result(url: str) -> EngineCrawlResult:
    """Build a minimal EngineCrawlResult for a successful crawl."""
    return EngineCrawlResult(
        original_url=url,
        normalized_url=canonical(url),
        final_url=canonical(url),
        status="success",
        classification=Classification.rendered,
        selected_strategy="HTTP_DECLARED_CRAWLER",
        attempted_strategies=(),
        http_status=200,
        headers={},
        content_type="text/html",
        html="<html>test</html>",
        text="test",
        extraction_method="http_html",
        quality_score=1.0,
        discovered_links=(),
        error=None,
    )


def _make_resolved_batch(batch: list[FrontierEntry]) -> dict[NormalizedUrl, EngineCrawlResult]:
    """Build a resolved dict with successful results for each entry."""
    return {entry.url: _make_engine_result(entry.url.raw) for entry in batch}


class _SpyExecuteCrawl:
    """Seam replacement that tracks calls and returns canned results."""

    def __init__(self, *batches: list[EngineCrawlResult]):
        self.batches = list(batches)
        self.call_count = 0

    async def __call__(self, payload_dict, *, settings, shutdown_event) -> ProducerEnvelope:
        self.call_count += 1
        idx = min(self.call_count - 1, len(self.batches) - 1)
        results = self.batches[idx] if self.batches else []
        return {
            "request_id": "spy-job",
            "submitted_count": len(results),
            "policy_schema_version": "1",
            "results": results,
        }


class _LoopStoreDouble:
    """Stateful mock store behaviour, kept out of the builder for the length gate."""

    def __init__(self, state: CrawlJobState) -> None:
        self.current = state
        self.persisted_visited = {url.raw for url in state.visited}

    async def aload(self, job_id: str) -> CrawlJobState:
        return self.current

    async def areload_state(self, job_id: str, *, frontier_limit: int | None = None):
        return replace(
            self.current,
            frontier=list(self.current.frontier),
            in_flight=list(self.current.in_flight),
            results=[],
            visited=OrderedUrlSet(),
            visited_mark=0,
            collections_delta=True,
            visited_total=len(self.persisted_visited),
            transient_retries=dict(self.current.transient_retries),
            stats=dict(self.current.stats),
        )

    async def aclaim_state(self, job_id: str) -> CrawlJobState:
        return self.current

    async def aknown_among(self, job_id: str, urls) -> set[str]:
        wanted = set(urls)
        found = {entry.url.raw for entry in self.current.frontier if entry.url.raw in wanted}
        found.update(url for url in self.persisted_visited if url in wanted)
        return found

    async def aoccupied_count(self, job_id: str, extra_urls) -> int:
        occupied = {entry.url.raw for entry in self.current.frontier}
        occupied.update(entry.url.raw for entry in self.current.in_flight)
        occupied.update(url.raw for url in self.current.visited)
        occupied.update(extra_urls)
        return len(occupied | self.persisted_visited)

    async def asave(self, job: CrawlJobState) -> bool:
        if job.collections_delta:
            self.persisted_visited.update(url.raw for url in job.visited)
            job.visited_total = len(self.persisted_visited)
            job.results.clear()
            job.visited.clear()
        self.current = job
        return True

    async def aset_status(self, job_id, new, *, expected, **kwargs) -> bool:
        self.current.status = new
        if kwargs.get("claimed_by") is not None and kwargs.get("claim_now") is not None:
            self.current.claimed_by = kwargs["claimed_by"]
            self.current.claimed_at = kwargs["claim_now"]
        if kwargs.get("clear_claim"):
            self.current.claimed_by = None
            self.current.claimed_at = None
        return True

    async def aclaim_running(self, job_id, claimed_by, *, now, claim_seconds=300.0) -> bool:
        self.current.claimed_by = claimed_by
        self.current.claimed_at = now
        self.current.status = JobStatus.RUNNING
        return True


def _loop_store(state: CrawlJobState) -> MagicMock:
    """A stateful mock store that reflects runner mutations across reloads."""
    double = _LoopStoreDouble(state)
    store = MagicMock(spec=JobStore)
    for name in (
        "aload",
        "areload_state",
        "aclaim_state",
        "aknown_among",
        "aoccupied_count",
        "asave",
        "aset_status",
        "aclaim_running",
    ):
        setattr(store, name, AsyncMock(side_effect=getattr(double, name)))
    store.arenew_job_claim = AsyncMock(return_value=True)
    store.ais_job_claim_fresh = AsyncMock(return_value=True)
    store.aretire_orphan_running = AsyncMock(return_value=True)
    return store


@pytest.mark.asyncio
async def test_loop_store_double_reload_matches_real_state_only_shape(job_store):
    root = canonical("https://example.com/root")
    seen = canonical("https://example.com/seen")
    with allow_on_loop():
        job = job_store.create(root.raw, CrawlPolicy())
        job.frontier = [FrontierEntry(root, 0)]
        job.visited = OrderedUrlSet([seen])
        job.results = [{"url": seen.raw, "status": "success"}]
        assert job_store.save(job) is True
    persisted = await job_store.aload(job.job_id)
    assert persisted is not None
    real = await job_store.areload_state(job.job_id)
    assert real is not None
    mocked = await _LoopStoreDouble(persisted).areload_state(job.job_id)
    assert (mocked.collections_delta, mocked.visited_total) == (
        real.collections_delta,
        real.visited_total,
    )
    assert mocked.results == [] == real.results
    assert list(mocked.visited) == [] == list(real.visited)
    assert [entry.url for entry in mocked.frontier] == [entry.url for entry in real.frontier]


@pytest.mark.asyncio
async def test_known_view_is_built_once_per_batch_not_per_page(tmp_path, monkeypatch):
    """#548/#2342: one bounded known view per batch, carrying the occupied count."""
    frontier_pages = 24
    state = _make_state(frontier_pages=frontier_pages)

    batch_results = [
        list(_make_resolved_batch(state.frontier[i : i + job_runner.BATCH_SIZE]).values())
        for i in range(0, frontier_pages, job_runner.BATCH_SIZE)
    ]

    store = _loop_store(state)
    executor = _SpyExecuteCrawl(*batch_results)
    job_runner.install_execute_crawl(executor)

    known_calls: list[int] = []
    original_known = job_runner.known_for_candidates

    async def counting_known(*args, **kwargs):
        known = await original_known(*args, **kwargs)
        known_calls.append(known.occupied_count())
        return known

    monkeypatch.setattr(job_runner, "known_for_candidates", counting_known)

    try:
        await job_runner.run_job(
            job_id="test-job",
            job_store=store,
            settings=CrawlerSettings(),
            shutdown_event=asyncio.Event(),
        )
    finally:
        job_runner.reset_execute_crawl()

    # The loop must actually have run to completion: three batches crawled.
    assert executor.call_count == 3, f"loop ran {executor.call_count} batches, expected 3"
    assert known_calls and all(count == frontier_pages for count in known_calls), (
        f"occupied count drifted across batches: {known_calls}"
    )
    assert len(known_calls) == executor.call_count, (
        f"known view built {len(known_calls)} times for {executor.call_count} batches"
    )


@pytest.mark.asyncio
async def test_pop_frontier_no_set_build_on_unlimited_job(tmp_path, monkeypatch):
    """#548: _pop_frontier does NOT build set(visited) when max_pages=0 -- the
    set was built before the ``max_pages > 0`` guard that is its only consumer.
    Main builds it unconditionally whenever in_flight is non-empty (RED).
    """
    state = _make_state(frontier_pages=10)
    state.in_flight = [
        FrontierEntry(url=canonical(f"https://example.com/flight{i}"), depth=1) for i in range(3)
    ]

    original_set = set
    set_builds = []

    def traced_set(iterable=(), /):
        if iterable is state.visited:
            set_builds.append("visited")
        return original_set(iterable)

    monkeypatch.setattr("builtins.set", traced_set)

    for _ in range(3):
        job_runner.pop_frontier(state)

    print(f"set() builds on visited: {len(set_builds)}")
    assert len(set_builds) == 0, (
        f"_pop_frontier built set(visited) {len(set_builds)} times on an "
        f"unlimited job (max_pages=0); the build is dead work before the "
        f"max_pages guard. tests/api/test_job_runner_known_threading.py::"
        f"test_pop_frontier_no_set_build_on_unlimited_job"
    )


@pytest.mark.asyncio
async def test_transient_requeue_survives_known_threading(tmp_path):
    """#548: a transient entry must still requeue under the threaded known set -- the caller discards the
    identity from ``known`` before requeueing so the retry can re-admit, and the frontier must end with
    exactly one copy.
    """
    state = _make_state(frontier_pages=1)
    entry = state.frontier[0]
    state.frontier.clear()  # _pop_frontier removed the batch; absorb requeues it
    resolved = {entry.url: _make_engine_result(entry.url.raw)}
    resolved[entry.url] = replace(
        _make_engine_result(entry.url.raw),
        classification=Classification.connection_error,  # transient
        status="failed",
        error=Classification.connection_error,
    )
    state.in_flight = [entry]
    known = {entry.url, canonical("https://example.com/other")}

    failed = await job_runner.absorb_batch(state, [entry], resolved, MagicMock(), known=known)

    assert failed == 0
    assert [e.url for e in state.frontier] == [entry.url], (
        "a transient entry was dropped from the frontier under the threaded "
        "known set; it must be requeued for retry "
        "(tests/api/test_job_runner_known_threading.py::"
        "test_transient_requeue_survives_known_threading)"
    )
    assert state.transient_retries.get(entry.url) == 1
    # The caller discarded it so the requeue could re-admit; the requeue
    # re-occupies the set (the retry is queued, so it counts against the cap).
    assert entry.url in known


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])
