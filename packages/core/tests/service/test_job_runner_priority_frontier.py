"""Frontier batch selection: FIFO without focus, priority-ranked with it."""

from __future__ import annotations

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.service.job_runner import BATCH_SIZE, pop_frontier
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry
from tests._policy_factories import canonical

_GOLDEN = ("http://a/one", "http://a/two", "http://a/three")


def _entry(url: str, depth: int = 0) -> FrontierEntry:
    return FrontierEntry(url=canonical(url), depth=depth)


def _job(urls: tuple[str, ...], *, max_pages: int | None = None) -> CrawlJobState:
    policy = (
        CrawlPolicy() if max_pages is None else CrawlPolicy(limits=CrawlPolicyLimits(max_pages=max_pages))
    )
    return CrawlJobState(job_id="priority-job", frontier=[_entry(url) for url in urls], policy=policy)


def _raw(entries: list[FrontierEntry]) -> list[str]:
    return [entry.url.raw for entry in entries]


def _with_depths(job: CrawlJobState, depths: tuple[int, ...]) -> CrawlJobState:
    job.frontier = [
        FrontierEntry(url=entry.url, depth=depth) for entry, depth in zip(job.frontier, depths, strict=True)
    ]
    return job


def test_without_focus_the_batch_is_the_frontier_in_order() -> None:
    """The golden default: no priority is the plain FIFO prefix, nothing reordered."""
    job = _job(_GOLDEN)
    assert _raw(pop_frontier(job)) == [canonical(url).raw for url in _GOLDEN]
    assert job.frontier == []


def test_an_all_ties_priority_reproduces_the_default_order_exactly() -> None:
    """A priority that cannot discriminate must change nothing, byte for byte."""
    urls = tuple(f"http://a/p{i}" for i in range(BATCH_SIZE + 2))
    default = pop_frontier(_job(urls))
    tied_job = _job(urls)
    tied = pop_frontier(tied_job, priority=lambda entry: 0.0)
    assert tied == default
    assert _raw(tied) == [canonical(url).raw for url in urls[:BATCH_SIZE]]
    assert _raw(tied_job.frontier) == [canonical(url).raw for url in urls[BATCH_SIZE:]]


def test_a_later_inserted_higher_priority_entry_is_popped_first() -> None:
    """The ninth entry wins over the eight earlier ones: selection, not just order."""
    urls = tuple(f"http://a/p{i}" for i in range(BATCH_SIZE + 1))
    high = canonical(urls[-1])
    job = _job(urls)
    batch = pop_frontier(job, priority=lambda entry: 1.0 if entry.url == high else 0.0)
    assert _raw(batch) == [high.raw, *(canonical(url).raw for url in urls[: BATCH_SIZE - 1])]
    assert _raw(job.frontier) == [canonical(urls[BATCH_SIZE - 1]).raw]


def test_page_cap_truncation_keeps_the_best_entries_and_drops_the_rest() -> None:
    job = _with_depths(_job(tuple(f"http://a/p{i}" for i in range(4)), max_pages=2), (0, 3, 1, 2))
    batch = pop_frontier(job, priority=lambda entry: float(entry.depth))
    assert [entry.depth for entry in batch] == [3, 2]
    assert job.frontier == []
    assert job.frontier_mark == 0
    assert job.stats["cap_truncated"] == 1
    assert sorted(url.raw for url in job.frontier_removed) == sorted(
        canonical(f"http://a/p{i}").raw for i in range(4)
    )


def test_a_full_page_budget_drains_the_frontier() -> None:
    """At the page cap the queue is emptied and reported, not popped one by one."""
    urls = ("http://a/one", "http://a/two")
    job = _job(urls, max_pages=1)
    job.visited.add(canonical("http://a/seen"))
    assert pop_frontier(job) == []
    assert job.frontier == []
    assert job.stats["cap_truncated"] == 1
    assert sorted(url.raw for url in job.frontier_removed) == sorted(canonical(url).raw for url in urls)


def test_a_partial_page_budget_without_focus_drops_the_overflow() -> None:
    """The FIFO path truncates too: the batch is the prefix and the rest is logged."""
    urls = tuple(f"http://a/p{i}" for i in range(4))
    job = _job(urls, max_pages=2)

    batch = pop_frontier(job)

    assert _raw(batch) == [canonical(url).raw for url in urls[:2]]
    assert job.frontier == []
    assert job.stats["cap_truncated"] == 1
    assert sorted(url.raw for url in job.frontier_removed) == sorted(canonical(url).raw for url in urls)


def test_a_prioritized_pop_leaves_the_mark_on_the_persisted_prefix() -> None:
    """Non-prefix removals shrink the persisted prefix to exactly what remains."""
    urls = tuple(f"http://a/p{i}" for i in range(BATCH_SIZE + 1))
    job = _job(urls)
    pop_frontier(job, priority=lambda entry: 1.0 if entry.url == canonical(urls[-1]) else 0.0)
    assert len(job.frontier) == 1
    assert job.frontier_mark == 1
    assert _raw(job.frontier) == [canonical(urls[-2]).raw]
