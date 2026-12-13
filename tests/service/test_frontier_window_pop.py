"""Pop semantics over a head window: in_flight first, then the queue's pos order.

A windowed load carries the queue's first rows, not all of them. These rows pin
the order, the page cap, and the next window after a save.
"""

from __future__ import annotations

from contextlib import closing

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.service.job_frontier import BATCH_SIZE, pop_frontier
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry
from tests._job_store_doubles import stored_frontier
from tests._policy_factories import canonical
from tests._policy_factories import job_store as store_on


def _entry(url: str, depth: int = 1) -> FrontierEntry:
    return FrontierEntry(url=canonical(url), depth=depth)


def _windowed(entries: list[FrontierEntry], *, max_pages: int | None = None) -> CrawlJobState:
    """A state shaped like a windowed load: a short list over a longer table."""
    policy = (
        CrawlPolicy() if max_pages is None else CrawlPolicy(limits=CrawlPolicyLimits(max_pages=max_pages))
    )
    return CrawlJobState(job_id="windowed-job", frontier=entries, policy=policy, frontier_windowed=True)


def _urls(entries: list[FrontierEntry]) -> list[str]:
    return [entry.url.raw for entry in entries]


def test_the_window_yields_its_rows_in_queue_order():
    """No in_flight and capacity to spare: the batch is the window as read."""
    window = [_entry(f"https://example.com/p{i}") for i in range(BATCH_SIZE)]
    job = _windowed(window)

    batch = pop_frontier(job)

    assert _urls(batch) == _urls(window)
    assert job.frontier == [], "a popped window left rows behind"


def test_in_flight_is_popped_before_any_queued_row():
    """The claimed rows come back first: they are already in flight.

    The mutant is a pop that reads the queue before the parked batch, which
    re-dispatches rows already running and drops the parked ones to the tail.
    """
    window = [_entry(f"https://example.com/p{i}") for i in range(BATCH_SIZE)]
    job = _windowed(window)
    claimed = [_entry("https://example.com/in-flight")]
    job.in_flight = claimed

    batch = pop_frontier(job)

    assert _urls(batch) == _urls(claimed)
    assert _urls(job.frontier) == _urls(window), "an in_flight pop consumed queued rows"


def test_a_short_window_over_a_long_queue_still_fills_the_batch():
    """The batch is a window, not a cap: only two rows read is still a short read."""
    window = [_entry(f"https://example.com/p{i}") for i in range(2)]
    job = _windowed(window)

    assert _urls(pop_frontier(job)) == _urls(window)


def test_a_window_shorter_than_the_room_left_is_not_a_truncation():
    """Two rows read with five pages of room is a short read, not a cap cut.

    The killer mutant lets the batch size stand in for the loaded rows: it then
    reads the capacity as the queue's size and truncates a queue that fits.
    """
    window = [_entry(f"https://example.com/p{i}") for i in range(2)]
    job = _windowed(window, max_pages=5)

    batch = pop_frontier(job)

    assert _urls(batch) == _urls(window)
    assert job.stats.get("cap_truncated", 0) == 0
    assert job.frontier_clear is False


def test_a_cap_above_the_window_keeps_the_whole_batch():
    """Capacity is a whole-queue fact: a window of eight with room keeps every row."""
    window = [_entry(f"https://example.com/p{i}") for i in range(BATCH_SIZE)]
    job = _windowed(window, max_pages=1000)

    batch = pop_frontier(job)

    assert len(batch) == BATCH_SIZE
    assert job.stats.get("cap_truncated", 0) == 0
    assert job.frontier_clear is False


def test_a_job_at_its_cap_returns_the_remainder_and_clears_the_queue():
    """Capacity below the window: the batch is the capacity, the rest is dropped."""
    window = [_entry(f"https://example.com/p{i}") for i in range(BATCH_SIZE)]
    job = _windowed(window, max_pages=5)

    batch = pop_frontier(job)

    assert len(batch) == 5
    assert batch == window[:5]
    assert job.stats["cap_truncated"] == 1
    assert job.frontier_clear is True, "a truncated queue must be dropped, not rewritten"
    assert job.frontier == []


def test_a_spent_cap_truncates_the_queue_without_a_window_read():
    """Capacity already zero: nothing pops, the whole queue is dropped."""
    window = [_entry(f"https://example.com/p{i}") for i in range(BATCH_SIZE)]
    job = _windowed(window, max_pages=5)
    job.visited.update({_entry(f"https://example.com/v{i}").url: None for i in range(5)})

    batch = pop_frontier(job)

    assert batch == []
    assert job.stats["cap_truncated"] == 1
    assert job.frontier_clear is True


def test_ticking_drains_the_queue_in_order_across_windows(tmp_path):
    """Pop, save, reload: the window advances by exactly one batch each tick.

    Twenty-one rows in an eight-row window needs three ticks, drained in seeded
    order; a window that re-read the same head would loop on the first batch.
    """
    with closing(store_on(tmp_path / "jobs.db")) as store:
        job = store.create("https://example.com/", CrawlPolicy())
        job.frontier.extend(_entry(f"https://example.com/p{i}") for i in range(20))
        store.save(job)
        seeded = _urls(job.frontier)

        drained: list[str] = []
        for _ in range(4):
            tick = store.reload_state(job.job_id, frontier_limit=BATCH_SIZE)
            assert tick is not None
            popped = pop_frontier(tick)
            if not popped:
                break
            store.save(tick)
            drained.extend(_urls(popped))

        assert drained == seeded
        assert stored_frontier(store, job.job_id) == []
