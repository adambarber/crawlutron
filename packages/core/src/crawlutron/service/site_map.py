"""Site-map endpoint support.

A "map" is the reachable-from-root URL set (in-page links + robots sitemaps +
feeds, gathered in a normal crawl); ``build_site_map`` yields a de-duplicated, stable-ordered list.
"""

from __future__ import annotations

from crawlutron.models.crawl_diagnostics import CrawlDiagnostics
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.policy_manifest import PolicyDecisionLog, PolicyManifest
from crawlutron.models.result_record import ProducerEnvelope
from crawlutron.models.site_map_response import SiteMapPayload
from crawlutron.service.response_shaping import frontier_link_url
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, admit_or_none, admit_with_reason


def build_site_map(crawl_response: ProducerEnvelope, *, host_policy: HostPolicy) -> SiteMapPayload:
    """Aggregate a crawl response's discovered URLs into a site map.

    Returns a SiteMapPayload: ``url`` = crawled root (final_url or original_url); links/sitemaps/
    feeds sorted+de-duplicated, ``all_urls`` = de-duplicated union in stable encounter order.
    """
    results = crawl_response["results"]
    result = results[0] if results else None
    diagnostics: CrawlDiagnostics = result.diagnostics if result is not None else {}
    robots = diagnostics.get("robots")
    discovery = diagnostics.get("discovery")
    raw_manifest = crawl_response.get("policy_manifest")
    crawl_manifest = PolicyManifest.model_validate(raw_manifest) if raw_manifest is not None else None
    decisions = PolicyDecisionLog.from_manifest(crawl_manifest, dedupe=True)

    root = (result.final_url or result.normalized_url) if result is not None else None
    if root is None and result is not None:
        root = admit_or_none(result.original_url, policy=host_policy)

    def _normalize(u: str | None) -> str | None:
        """Canonicalize every emitted URL: sort query params, strip fragments/
        default ports, resolve origin-relative paths; drop anything not
        normalizable rather than leak it raw."""
        if not u:
            return None
        if root is not None:
            normalized, reason = root.resolve_with_reason(u)
        else:
            normalized, reason = admit_with_reason(u, policy=host_policy)
        if normalized is None:
            decisions.denial(u, classification=reason)
            return None
        return normalized.raw

    links = _discovered_link_roots(result, root=root, host_policy=host_policy, decisions=decisions)
    sitemaps = [n for u in (robots.get("sitemaps") or []) if (n := _normalize(u))] if robots else []
    sitemap_urls = (
        [n for u in (discovery.get("sitemap_urls") or []) if (n := _normalize(u))] if discovery else []
    )
    feeds = [n for u in (discovery.get("feeds") or []) if (n := _normalize(u))] if discovery else []

    all_urls: list[str] = []
    seen: set[str] = set()
    for u in links + sitemaps + sitemap_urls + feeds:
        if u and u not in seen:
            seen.add(u)
            all_urls.append(u)

    return {
        "url": root.raw if root is not None else None,
        "links": sorted(set(links)),
        "sitemaps": sorted(set(sitemaps + sitemap_urls)),
        "feeds": sorted(set(feeds)),
        "all_urls": all_urls,
        "policy_manifest": decisions.manifest().model_dump(mode="json"),
    }


def _discovered_link_roots(
    result: EngineCrawlResult | None,
    *,
    root: NormalizedUrl | None,
    host_policy: HostPolicy,
    decisions: PolicyDecisionLog,
) -> list[str]:
    """The discovered links, resolved against the crawl's own root."""
    links: list[str] = []
    for link in result.discovered_links if result is not None else ():
        link_url = frontier_link_url(
            link,
            policy=host_policy,
            resolve_against=root,
            decisions=decisions,
        )
        if link_url is not None:
            links.append(link_url.raw)
    return links
