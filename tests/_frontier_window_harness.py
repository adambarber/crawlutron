"""Shared fixtures for the frontier head-window suites."""

from __future__ import annotations

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.service.job_frontier import BATCH_SIZE, pop_frontier
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, JobStore

__all__ = [
    "BATCH_SIZE",
    "CrawlJobState",
    "CrawlPolicy",
    "CrawlPolicyLimits",
    "FrontierEntry",
    "JobStore",
    "pop_frontier",
    "window_policy",
    "windowed_job",
]


def window_policy(max_pages: int | None = None) -> CrawlPolicy:
    """A policy for a head-window exercise: default unless ``max_pages`` is set."""
    if max_pages is None:
        return CrawlPolicy()
    return CrawlPolicy(limits=CrawlPolicyLimits(max_pages=max_pages))


def windowed_job(
    entries: list[FrontierEntry],
    *,
    max_pages: int | None = None,
    job_id: str = "windowed-job",
) -> CrawlJobState:
    """A state shaped like a windowed load: a short list over a longer table."""
    return CrawlJobState(
        job_id=job_id, frontier=entries, policy=window_policy(max_pages), frontier_windowed=True
    )
