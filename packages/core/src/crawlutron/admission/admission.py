"""Job admission: gates, sitemap candidates, caps and requeue."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from crawlutron.admission.admission_links import (
    AdmissionOutcome,
    admit_discovered_links,
    remaining_page_capacity,
)
from crawlutron.admission.admission_scope import LinkCandidate
from crawlutron.admission.occupied import OccupiedSet, occupied_size
from crawlutron.admission.policy import PolicyLike, PolicyTier, discovery_flags, read_policy
from crawlutron.config.settings_cache import get_cached_settings
from crawlutron.models.crawl_extraction_method import CrawlExtractionMethod
from crawlutron.models.policy_manifest import PolicyDecisionLog, PolicyRule
from crawlutron.service.effects import EffectContainer, EffectOutcome, raise_for_effect_failure
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, job_max_pages
from crawlutron.transport.fetch_helpers import fetch_sitemap_urls
from crawlutron.transport.fetchers import default_http_fetcher
from crawlutron.transport.robots import FetchAndDecode, RobotsRules, load_robots_rules, robots_allows
from crawlutron.transport.scheduler import DomainScheduler
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, admit_or_none
from safe_url.scope_match import scope_allows

if TYPE_CHECKING:
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron.models.crawl_policy import CrawlPolicy

_logger = logging.getLogger(__name__)


class RobotsGate:
    def __init__(
        self,
        policy: CrawlPolicy,
        host_policy: HostPolicy,
        fetch_and_decode: FetchAndDecode | None = None,
    ) -> None:
        self._host_policy = host_policy
        self._timeout_seconds = policy.limits.timeout_seconds
        self._fetch_and_decode = fetch_and_decode

    async def _rules(self, url: NormalizedUrl) -> RobotsRules:
        return await load_robots_rules(
            url,
            default_http_fetcher,
            self._timeout_seconds,
            fetch_and_decode=self._fetch_and_decode,
            policy=self._host_policy,
        )

    async def allows(self, url: NormalizedUrl) -> bool:
        loaded = await self._rules(url)
        return robots_allows(url, loaded.rules)

    async def crawl_delay(self, url: NormalizedUrl) -> float | None:
        loaded = await self._rules(url)
        return loaded.crawl_delay


@dataclass
class JobAdmissionContext:
    policy: CrawlPolicy
    host_policy: HostPolicy
    max_depth: int
    max_pages: int
    scope: NormalizedUrl | None
    want_document_bodies: bool
    respect_robots: bool
    seed_sitemaps: bool
    timeout_seconds: float
    robots: RobotsGate
    scheduler: DomainScheduler

    def commit_crawl_delay(self, domain: str, delay: float) -> None:
        """The site-keyed seam: the floor lands on the admission scheduler; the
        engine path re-commits onto its own scheduler from live robots (#577)."""
        self.scheduler.set_domain_min_delay(domain, delay)

    @classmethod
    def create(
        cls,
        policy: PolicyLike | None,
        tier: PolicyTier,
        settings: CrawlerSettings | None,
        fetch_and_decode: FetchAndDecode | None = None,
    ) -> JobAdmissionContext:
        """The admission gate's own view of a policy: ``tier`` and ``settings``
        stay separate because they answer different questions -- the tier defines
        an omitted limit, settings configure the scheduler.
        """
        normalized = read_policy(policy, tier)
        limits = normalized.limits
        active_settings = settings or get_cached_settings()
        host_policy = HostPolicy.from_settings(active_settings)
        robots = RobotsGate(normalized, host_policy, fetch_and_decode)
        scheduler = DomainScheduler.from_settings(
            active_settings,
            global_limit=active_settings.global_concurrency,
            max_rps=limits.max_rps,
        )
        discovery = discovery_flags(normalized)
        return cls(
            policy=normalized,
            host_policy=host_policy,
            max_depth=limits.max_depth,
            max_pages=limits.max_pages,
            scope=NormalizedUrl(normalized.scope, policy=host_policy) if normalized.scope else None,
            want_document_bodies=normalized.extraction is CrawlExtractionMethod.DOCUMENT,
            respect_robots=limits.respect_robots,
            seed_sitemaps=discovery.sitemaps,
            timeout_seconds=limits.timeout_seconds,
            robots=robots,
            scheduler=scheduler,
        )


def admitted_page_identities(job: CrawlJobState, *, host_policy: HostPolicy) -> set[NormalizedUrl]:
    """Union of canonical identities already admitted across the job's state.
    No normalization pass here: entries are canonical by construction (ingress and
    the shared chokepoint normalize once at the storage boundary).
    """
    # Every stored form is admitted at its write edge, so the union is already
    # canonical identities -- no second normalization or host-policy pass here.
    return set(job.visited) | {entry.url for entry in job.in_flight} | {entry.url for entry in job.frontier}


def normalize_sitemap_candidates(
    found: Iterable[tuple[NormalizedUrl, str | None]],
    *,
    scope: NormalizedUrl | None,
    decisions: PolicyDecisionLog | None = None,
) -> list[tuple[NormalizedUrl, str | None]]:
    """Dedupe and scope-filter already-admitted sitemap candidates.

    The pairs were admitted at the one place that knew their base, so this funnel
    only dedupes and applies the scope -- no admission step is re-spelled.
    """
    candidates: list[tuple[NormalizedUrl, str | None]] = []
    seen: set[NormalizedUrl] = set()
    for loc, lastmod in found:
        if loc in seen:
            continue
        if not scope_allows(scope, loc):
            if decisions is not None:
                decisions.record(loc.raw, PolicyRule.SCOPE)
            continue
        seen.add(loc)
        candidates.append((loc, lastmod))
    return candidates


def _record_cap_flag(job: CrawlJobState, stat_key: str, level: int, event: str) -> None:
    """Set a once-only cap stat on ``job``, logging the first time only. Private:
    the two cap signals are this module's whole cap vocabulary, and a public
    version would let a caller pair a stat key with the wrong log event.
    """
    if job.stats.get(stat_key, 0) == 0:
        _logger.log(
            level,
            event,
            extra={"job_id": job.job_id, "max_pages": job_max_pages(job.policy, job.tier)},
        )
    job.stats[stat_key] = 1


def record_cap_truncated(job: CrawlJobState) -> None:
    """The crawl hit its page cap and stopped adding pages."""
    _record_cap_flag(job, "cap_truncated", logging.INFO, "job_runner_cap_truncated")


def _record_cap_frontier(job: CrawlJobState) -> None:
    """The frontier ceiling stopped discovery: distinct from ``cap_truncated`` (page cap)
    so a caller can tell "we stopped discovering" from "the site ended"."""
    _record_cap_flag(job, "cap_frontier", logging.INFO, "job_runner_cap_frontier")


def record_cap_overcommitted(job: CrawlJobState) -> None:
    """The crawl was admitted past its cap; the overflow is reported, not refused."""
    _record_cap_flag(job, "cap_overcommitted", logging.WARNING, "job_runner_cap_overcommitted")


async def admit_job_links(
    job: CrawlJobState,
    links: Iterable[LinkCandidate],
    *,
    source_depth: int,
    context: JobAdmissionContext,
    known: set[NormalizedUrl] | OccupiedSet | None = None,
    decisions: PolicyDecisionLog | None = None,
) -> AdmissionOutcome:
    """Admit ``links`` for ``job``; pass ``known`` to thread the occupied set by
    value -- ``None`` derives it from job state (the first admission)."""
    if known is None:
        known = admitted_page_identities(job, host_policy=context.host_policy)
    outcome = await admit_discovered_links(
        links,
        source_depth=source_depth,
        max_depth=context.max_depth,
        max_pages=context.max_pages,
        known=known,
        frontier=job.frontier,
        # A newly discovered link has no focus score yet: the persisted
        # priority stays the deliberate zero until a focus policy assigns one.
        make_entry=lambda link: FrontierEntry(url=link.normalized_url, depth=link.depth),
        scope=context.scope,
        want_document_bodies=context.want_document_bodies,
        respect_robots=context.respect_robots,
        robots_allows=context.robots.allows,
        robots_crawl_delay=context.robots.crawl_delay,
        commit_crawl_delay=context.commit_crawl_delay,
        host_policy=context.host_policy,
        robots_timeout_seconds=context.timeout_seconds,
        # A windowed load carries the queue's head; the ceiling bounds the queue.
        frontier_extra=job.frontier_extra(),
        decisions=decisions,
    )
    if outcome.cap_blocked:
        record_cap_truncated(job)
    if outcome.cap_truncated:
        _record_cap_frontier(job)
    return outcome


def _requeue_page_identities(
    job: CrawlJobState,
    known: set[NormalizedUrl] | OccupiedSet,
    candidates: Iterable[FrontierEntry],
) -> tuple[list[FrontierEntry], int]:
    """Re-admit already-admitted entries, counting how far past the cap they
    go -- the one path that may admit past it, since these are retries of already
    paid-for work. ``known`` is mutated, so a duplicate identity admits once.
    """
    accepted: list[FrontierEntry] = []
    overcommitted = 0
    max_pages = job_max_pages(job.policy, job.tier)
    for entry in candidates:
        identity = entry.url
        if identity in known:
            continue
        capacity = remaining_page_capacity(occupied_size(known), max_pages)
        if capacity is not None and capacity <= 0:
            overcommitted += 1
        accepted.append(FrontierEntry(url=identity, depth=entry.depth, priority=entry.priority))
        known.add(identity)
    return accepted, overcommitted


def requeue_admitted_pages(
    job: CrawlJobState,
    entries: Iterable[FrontierEntry],
    context: JobAdmissionContext,
    known: set[NormalizedUrl] | OccupiedSet | None = None,
) -> AdmissionOutcome:
    """Re-admit already-admitted identities onto the frontier.

    ``known`` threads the caller's occupied set; ``None`` derives it from
    job state, the shape the first admission used."""
    if known is None:
        known = admitted_page_identities(job, host_policy=context.host_policy)
    accepted_entries, overcommitted = _requeue_page_identities(job, known, entries)
    job.frontier.extend(accepted_entries)
    if overcommitted:
        record_cap_overcommitted(job)
    return AdmissionOutcome(accepted=len(accepted_entries), cap_overcommitted=overcommitted)


async def fetch_job_sitemap_candidates(
    root_url: str, context: JobAdmissionContext, container: EffectContainer
) -> list[str]:
    """Sitemap candidates for a job root; TIMED_OUT returns none and FAILURE/CRASHED raise.

    FAILURE re-raises its refusal; CRASHED raises its StorageError cause or EffectCrashError;
    the origin comes from the admitted ``NormalizedUrl`` and runs under the FETCH bound.
    """
    try:
        canonical_root = NormalizedUrl(root_url, policy=context.host_policy)
    except ValueError:
        return []
    sitemap_url = admit_or_none(f"{canonical_root.origin}/sitemap.xml", policy=context.host_policy)
    if sitemap_url is None:
        return []
    found: list[tuple[NormalizedUrl, str | None]] = []

    async def _collect() -> None:
        found.extend(
            await fetch_sitemap_urls(
                default_http_fetcher,
                sitemap_url,
                context.timeout_seconds,
                host_policy=context.host_policy,
            )
        )

    result = await container.fetch(
        url=sitemap_url.raw,
        timeout_seconds=context.timeout_seconds,
        op=_collect,
        caller_timeout_seconds=context.timeout_seconds,
    )
    if result.outcome is EffectOutcome.TIMED_OUT:
        return []
    raise_for_effect_failure(result)
    return sorted({loc.raw for loc, _lastmod in found})


__all__ = [
    "JobAdmissionContext",
    "RobotsGate",
    "admit_job_links",
    "admitted_page_identities",
    "fetch_job_sitemap_candidates",
    "normalize_sitemap_candidates",
    "record_cap_overcommitted",
    "record_cap_truncated",
    "requeue_admitted_pages",
]
