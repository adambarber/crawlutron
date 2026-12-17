"""The crawl request pipeline's robots admission helpers: load and refusal."""

from __future__ import annotations

from typing import TYPE_CHECKING

from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.crawl_task import CrawlTask
from crawlutron.models.taxonomy import Classification
from crawlutron.transport import robots as robots_policy
from crawlutron.transport.results import TerminalResult, skipped_engine_result
from crawlutron.transport.robots import RobotsRules
from safe_url.normalized_url import NormalizedUrl

if TYPE_CHECKING:
    from crawlutron.orchestration.request_pipeline import PipelineState

__all__ = ["load_crawl_robots", "robots_disallowed_result"]


async def load_crawl_robots(state: PipelineState, target_url: NormalizedUrl) -> RobotsRules:
    """Load one target origin's robots rules through the shared crawl cache."""
    return await robots_policy.load_robots_rules(
        target_url,
        state.fetcher,
        state.policy.limits.timeout_seconds,
        fetch_and_decode=state.dependencies.fetch_and_decode,
        policy=state.host_policy,
    )


async def robots_disallowed_result(state: PipelineState, job: CrawlTask) -> EngineCrawlResult:
    """The refusal result for a job robots disallows, recorded on the crawl's manifest.

    The loaded policy says WHY: a forbidding policy, a refused one and an
    unreachable one all deny, and the caller is told which.
    """
    loaded = await load_crawl_robots(state, job.normalized_url)
    state.decisions.robots_disallowed(job.normalized_url.raw)
    return skipped_engine_result(
        TerminalResult(
            original_url=job.original_url,
            normalized_url=job.normalized_url,
            strategy=None,
            classification=Classification.robots_disallowed,
            error=loaded.source.error_code,
            diagnostics={
                "robots": {
                    "allowed": False,
                    "sitemaps": [],
                    "evaluation": loaded.source.value,
                    "truncated": loaded.truncated,
                }
            },
        )
    )
