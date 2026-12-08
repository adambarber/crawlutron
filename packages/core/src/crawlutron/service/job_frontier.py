"""Turn a job's persisted frontier into the next engine batch."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from crawlutron.admission.admission import record_cap_overcommitted, record_cap_truncated
from crawlutron.admission.admission_links import remaining_page_capacity
from crawlutron.admission.policy import read_policy
from crawlutron.focus import select_priority_batch
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, job_max_pages, normalize_job_state

__all__ = ["BATCH_SIZE", "job_batch_timeout_seconds", "job_engine_payload", "pop_frontier"]

#: One job tick holds a small page batch so pause and cancel stay responsive.
BATCH_SIZE = 8


def pop_frontier(
    job: CrawlJobState,
    *,
    priority: Callable[[FrontierEntry], float] | None = None,
) -> list[FrontierEntry]:
    """Take the next batch off the job's frontier.

    ``priority`` ranks the queue when focus is active; without it the queue drains
    strictly in order, byte-identical to the FIFO behavior.
    """
    normalize_job_state(job)
    max_pages = job_max_pages(job.policy, job.tier)
    if job.in_flight:
        if max_pages > 0:
            fixed_count = len(job.visited) + sum(1 for entry in job.in_flight if entry.url not in job.visited)
            if fixed_count > max_pages:
                record_cap_overcommitted(job)
        return list(job.in_flight[:BATCH_SIZE])
    capacity = remaining_page_capacity(len(job.visited), max_pages)
    if capacity is not None and capacity <= 0:
        if job.frontier:
            record_cap_truncated(job)
        job.frontier_removed.extend(entry.url for entry in job.frontier)
        del job.frontier[:]
        return []
    count = min(BATCH_SIZE, len(job.frontier))
    if capacity is not None:
        count = min(count, capacity)
    truncating = capacity is not None and count == capacity and count < len(job.frontier)
    if priority is not None:
        selected, remaining = select_priority_batch(job.frontier, count, priority=priority)
        if truncating:
            record_cap_truncated(job)
            job.frontier_removed.extend(entry.url for entry in job.frontier)
            job.frontier_mark = 0
            del job.frontier[:]
        else:
            job.frontier_removed.extend(entry.url for entry in selected)
            # normalize_job_state re-derived the mark as the whole frontier above.
            job.frontier_mark = len(remaining)
            for entry in selected:
                del job.frontier[job.frontier.index(entry)]
        return selected
    if truncating:
        record_cap_truncated(job)
        job.frontier_removed.extend(entry.url for entry in job.frontier[count:])
        del job.frontier[count:]
    batch = list(job.frontier[:count])
    job.frontier_removed.extend(entry.url for entry in batch)
    job.frontier_mark = max(0, job.frontier_mark - count)
    del job.frontier[:count]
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
