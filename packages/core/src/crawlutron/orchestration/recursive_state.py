"""The recursive crawl's data model: fixed run wiring, per-batch state, admitted types.

The run record is frozen at start and the state carrier is rewritten per batch, so a
stage signature ``(run, state, ...)`` says which values it may rewrite.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from crawlutron.admission.admission_links import AdmittedLink
from crawlutron.admission.admission_scope import ROBOTS_CHUNK_DEADLINE_SLACK_SECONDS
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.crawl_task import CrawlTask
from crawlutron.models.policy_manifest import PolicyDecisionLog
from crawlutron.orchestration.resource_governor import ResourceGovernor
from crawlutron.storage.spill_store import CrawlSpillStore
from crawlutron.transport.scheduler import DomainScheduler
from crawlutron_admit.sensing.pressure_gates import ResourceGate
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl


@dataclass(frozen=True, slots=True)
class CrawlRun:
    """One recursive crawl's fixed configuration and wiring, frozen at start.

    Per-batch state lives in ``CrawlState``; the two never mix, so a stage
    signature ``(run, state, ...)`` says which values it may rewrite.
    """

    scheduler: DomainScheduler
    worker: Callable[[CrawlTask], Awaitable[EngineCrawlResult]]
    robots_allows: Callable[[NormalizedUrl], Awaitable[bool]]
    robots_crawl_delay: Callable[[NormalizedUrl], Awaitable[float | None]] | None
    robots_disallowed: Callable[[CrawlTask], Awaitable[EngineCrawlResult]]
    sitemap_seeds: Callable[[], Awaitable[list[NormalizedUrl]]]
    spill: CrawlSpillStore | None
    request_id: str
    max_depth: int
    max_pages: int
    respect_robots: bool
    include_html: bool
    include_text: bool
    want_document_bodies: bool
    scope: NormalizedUrl | None
    global_concurrency: int
    seed_sitemaps: bool
    resource_gate: ResourceGate
    admission: ResourceGovernor
    host_policy: HostPolicy
    max_spill_payload_bytes: int | None = None
    delivery_failures: list[int] = field(default_factory=list)
    robots_timeout_seconds: float = 30.0
    # Slack past that timeout before the chunk deadline fires; the recursive
    # path tunes it exactly as link admission does.
    robots_deadline_slack_seconds: float = ROBOTS_CHUNK_DEADLINE_SLACK_SECONDS
    decisions: PolicyDecisionLog = field(default_factory=PolicyDecisionLog)


@dataclass(slots=True)
class CrawlState:
    """The only mutable carrier of one recursive crawl: rewritten per batch."""

    frontier: deque[tuple[int, CrawlTask]]
    visited: set[NormalizedUrl]
    next_index: int
    # The threaded occupied set: each admission's ``known_delta`` unioned
    # in, so each expansion dedupes against the value without re-deriving it.
    known: set[NormalizedUrl]
    page_count: int = 0
    transient_requeues: dict[NormalizedUrl, int] = field(default_factory=dict)
    cap_truncated: bool = False
    #: Relevance ranking while focus is active; None keeps strict frontier order.
    priority: Callable[[tuple[int, CrawlTask]], float] | None = None

    def make_admitted_task(self, link: AdmittedLink) -> tuple[int, CrawlTask]:
        task = CrawlTask(
            index=self.next_index,
            original_url=link.original_url,
            normalized_url=link.normalized_url,
        )
        self.next_index += 1
        return link.depth, task


__all__ = ["CrawlRun", "CrawlState"]
