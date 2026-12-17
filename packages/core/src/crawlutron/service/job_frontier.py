"""Turn a job's persisted frontier into the next engine batch."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from crawlutron.admission.admission import record_cap_overcommitted, record_cap_truncated
from crawlutron.admission.admission_links import remaining_page_capacity
from crawlutron.admission.policy import read_policy
from crawlutron.focus import select_priority_batch
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, job_max_pages, normalize_job_state

__all__ = [
    "BATCH_SIZE",
    "job_batch_timeout_seconds",
    "job_engine_payload",
    "pop_frontier",
]

#: One job tick holds a small page batch so pause and cancel stay responsive.
BATCH_SIZE = 8


def pop_frontier(
    job: CrawlJobState,
    *,
    priority: Callable[[FrontierEntry], float] | None = None,
) -> list[FrontierEntry]:
    """Take the next batch off the job's frontier.

    ``priority`` ranks the whole queue; a windowed load holds the head only, so a
    ranker there is a ``ValueError`` rather than a silent ranking of eight rows.
    """
    normalize_job_state(job)
    max_pages = job_max_pages(job.policy, job.tier)
    if job.in_flight:
        if max_pages > 0:
            fixed_count = job.visited_count() + sum(
                1 for entry in job.in_flight if entry.url not in job.visited
            )
            if fixed_count > max_pages:
                record_cap_overcommitted(job)
        return list(job.in_flight[:BATCH_SIZE])
    available = len(job.frontier)
    capacity = remaining_page_capacity(job.visited_count(), max_pages)
    if capacity is not None and capacity <= 0:
        if available:
            record_cap_truncated(job)
        job.discard_logged_frontier(job.frontier[:], mark=0)
        # The queue is dropped whole: one DELETE, not a per-row removal log.
        job.frontier_clear = True
        return []
    count = min(BATCH_SIZE, available)
    if capacity is not None:
        count = min(count, capacity)
    # Capacity is a whole-queue fact: a batch cut below the queue is a truncation.
    truncating = capacity is not None and count == capacity and count < available
    if priority is not None:
        if job.frontier_windowed:
            raise ValueError("a ranker needs the whole queue; this state holds a head window")
        selected, remaining = select_priority_batch(job.frontier, count, priority=priority)
        if truncating:
            record_cap_truncated(job)
            job.discard_logged_frontier(job.frontier[:], mark=0)
            job.frontier_clear = True
        else:
            # Loads route frontier through assign -> slice __setitem__ -> order bump,
            # so the mark can never read as a valid saved prefix.
            job.discard_logged_frontier(selected, mark=len(remaining))
        return selected
    if truncating:
        record_cap_truncated(job)
        job.frontier_clear = True
    batch = list(job.frontier[:count])
    dropped = job.frontier[count:] if truncating else []
    job.discard_logged_frontier([*dropped, *batch], mark=max(0, job.frontier_mark - count))
    return batch


def job_engine_payload(job: CrawlJobState, batch: Sequence[FrontierEntry]) -> CrawlRequest:
    urls = [entry.url.raw for entry in batch]
    policy = read_policy(job.policy, job.tier)
    policy = policy.model_copy(update={"limits": policy.limits.model_copy(update={"max_depth": 0})})
    return CrawlRequest(urls=urls, policy=policy)


def job_batch_timeout_seconds(payload: CrawlRequest) -> float:
    """Per-URL policy budget across the batch's URLs."""
    url_count = len(payload.urls) if payload.urls is not None else 1
    return payload.policy.limits.total_url_budget_seconds * url_count
