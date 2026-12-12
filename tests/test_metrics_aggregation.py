"""`/metrics` must report the service, not whichever worker answered -- one
worker's numbers used to read as total traffic, and the gate tunes itself from
them. Counter/gauge is the design: counters sum, gauges (shared cgroup) never.
"""

import asyncio

import pytest

from crawlutron.runtime.metrics import MetricsStore
from crawlutron.storage.coordination_counters import CoordinationCounters
from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
from tests._result_builders import engine_result


@pytest.fixture
def make_counters(tmp_path):
    """An owned CoordinationCounters factory: every store a test creates is closed.

    The rebind contract never closes a displaced store (it may be shared), so
    the test that created it is the one that closes it.
    """
    created: list[CoordinationCounters] = []

    def make(name: str = "coordination.db") -> CoordinationCounters:
        store = CoordinationCounters(tmp_path / name)
        created.append(store)
        return store

    yield make
    for store in created:
        store.close()


async def _observe_one_success(metrics: MetricsStore) -> None:
    """One successful result against `metrics`, named because five tests need exactly
    this and ``results`` is a declared record now -- spelling the two-line call five
    times is five chances for one to drift into a dict and test nothing.
    """
    await metrics.observe_crawl(results=[engine_result("http://example.com/a", "rendered")])


def _two_workers(make_counters):
    """Two workers over one shared store, both owned by the test."""
    return MetricsStore(counters=make_counters()), MetricsStore(counters=make_counters())


async def test_counters_are_summed_across_workers(tmp_path, make_counters):
    """The defect, stated as a test."""
    first, second = _two_workers(make_counters)

    await _observe_one_success(first)
    await _observe_one_success(second)

    # Each worker alone saw one result; the endpoint must report two.
    assert "crawler_crawl_results_total 2.0" in await first.as_prometheus()


async def test_a_worker_reports_totals_it_did_not_produce(tmp_path, make_counters):
    """Reading one worker must still show the whole service: otherwise a scraper gets
    a different answer by which worker the load balancer picked -- an answer that
    looks live, worse than a stale one.
    """
    first, second = _two_workers(make_counters)
    await second.observe_search(provider="tavily", results=7)

    assert "crawler_search_results_total 7.0" in await first.as_prometheus()


async def test_labelled_series_are_summed_not_overwritten(tmp_path, make_counters):
    """Strategy and classification counts are labels on one series.

    Two workers each using the same strategy must not overwrite each other's
    contribution, which is the same lost-update shape the cookie jar had.
    """
    first, second = _two_workers(make_counters)
    named = engine_result("http://example.com/a", "rendered", selected_strategy=HTTP_DECLARED_CRAWLER)
    await first.observe_crawl(results=[named])
    await second.observe_crawl(results=[named])

    assert (
        f'crawler_strategy_results_total{{strategy="{HTTP_DECLARED_CRAWLER}"}} 2.0'
        in await first.as_prometheus()
    )


async def test_gauges_are_reported_per_worker_and_never_summed(tmp_path, make_counters):
    """A shared cgroup reading is the same in every worker; summing would report 2.0
    when neither process is over budget -- an alert that fires on a healthy service
    and a signal that stops meaning anything once the worker count changes.
    """
    first, second = _two_workers(make_counters)
    first.resource_memory_utilization = 0.25
    second.resource_memory_utilization = 0.25

    text = await first.as_prometheus()
    assert "crawler_resource_memory_utilization 0.2500" in text
    assert "crawler_resource_memory_utilization 0.5000" not in text


async def test_a_worker_with_no_shared_store_still_reports_its_own_counters():
    """Single-process operation must not require a database.

    The store is what makes the numbers a service total; without it they are
    one process's, which is the whole service in the deployment that ships.
    """
    metrics = MetricsStore()
    await metrics.observe_crawl(results=[engine_result("http://example.com/a", "rendered")])

    assert "crawler_crawl_results_total 1.0" in await metrics.as_prometheus()


async def test_reset_clears_the_shared_store_not_just_local_fields(tmp_path, make_counters):
    """A reset that only cleared memory would leave the next read unchanged.

    Test isolation depends on it, and so does an operator who resets counters
    after an incident and expects the endpoint to agree.
    """
    first, second = _two_workers(make_counters)
    await _observe_one_success(first)
    await _observe_one_success(second)

    await asyncio.to_thread(first.reset)

    assert "crawler_crawl_results_total 0.0" in await second.as_prometheus()


async def test_the_counters_read_as_one_record(tmp_path, make_counters):
    """The counters read as one typed record handed out by the store, not as a
    pile of per-name accessors: every family lands on a named field built from
    one read of the backing store."""
    store = MetricsStore(counters=make_counters("record.db"))
    await store.observe_crawl(
        results=[engine_result("http://example.com/a", "rendered", selected_strategy=HTTP_DECLARED_CRAWLER)],
        elapsed_ms=12.5,
    )
    await store.observe_search(provider="tavily", results=2, elapsed_ms=3.5)
    await store.record_throttle()

    record = await store.snapshot()

    assert record.crawl_requests_total == 1.0
    assert record.crawl_results_total == 1.0
    assert record.total_elapsed_ms == 12.5
    assert record.search_requests_total == 1.0
    assert record.search_results_total == 2.0
    assert record.search_total_elapsed_ms == 3.5
    assert record.resource_throttle_batches_total == 1.0
    assert record.strategy_counts == {HTTP_DECLARED_CRAWLER: 1.0}
    assert record.search_provider_counts == {"tavily": 2.0}


async def test_the_exposition_reads_the_backing_store_once(tmp_path, monkeypatch, make_counters):
    """One scrape is one snapshot: the exposition reads the shared store a
    single time, not once per labelled family (three SELECTs per scrape was
    the accessor pile paying per property)."""
    counters = make_counters("scrape.db")
    store = MetricsStore(counters=counters)
    reads = [0]
    original = CoordinationCounters.snapshot

    def counted(self):
        reads[0] += 1
        return original(self)

    monkeypatch.setattr(CoordinationCounters, "snapshot", counted)
    await store.as_prometheus()

    assert reads[0] == 1, f"the exposition read the backing store {reads[0]} times"


async def test_a_late_bind_carries_counters_recorded_before_it(tmp_path, make_counters):
    """The bind must add to the shared store, never replace what it finds: a worker
    that served requests during boot has counters the new store lacks, and treating a
    non-empty store as propagated drops them invisibly for the process's life.
    """
    metrics = MetricsStore()
    await metrics.observe_crawl(results=[engine_result("http://example.com/before", "rendered")])

    shared = make_counters("late-bind.db")
    peer = MetricsStore()
    await peer.bind_counters(shared)
    await peer.observe_crawl(results=[engine_result("http://example.com/peer", "rendered")])

    await metrics.bind_counters(shared)
    assert metrics.local_counters == {}

    total = (await shared.asnapshot())["crawl_results_total"]
    assert total == 2.0, f"the pre-bind counter was dropped: {total} instead of 2"
