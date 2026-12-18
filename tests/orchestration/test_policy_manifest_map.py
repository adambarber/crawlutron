"""Policy manifest decisions on the /v1/map site-map payload."""

from __future__ import annotations

from crawlutron.models.discovered_link import DiscoveredLink
from crawlutron.models.policy_manifest import PolicyDecision, PolicyManifest, PolicyRule
from crawlutron.models.result_record import ProducerEnvelope
from crawlutron.models.site_map_response import SiteMapPayload, SiteMapResponse
from crawlutron.service.site_map import build_site_map
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, refusal_literals
from tests._crawl_runners import crawled_results
from tests._result_builders import engine_result

_DENIED_HOST_POLICY = HostPolicy.from_strings("", "denied.example")


def _host_refusal() -> PolicyDecision:
    return PolicyDecision(
        url="http://denied.example/x",
        verdict="denied",
        rule=PolicyRule.HOSTS_DENIED,
        classification="host_denied",
    )


def _link_envelope(*, seed: PolicyManifest | None = None) -> ProducerEnvelope:
    """One rendered root with one host-denied discovered link."""
    root = NormalizedUrl("http://example.com/", policy=HostPolicy.unrestricted())
    link = DiscoveredLink(
        url="http://denied.example/x",
        normalized_url=NormalizedUrl("http://denied.example/x", policy=HostPolicy.unrestricted()),
        text="",
        rel=[],
        source_url=root,
        host="denied.example",
        is_same_host=False,
    )
    envelope: ProducerEnvelope = {
        "request_id": "map",
        "submitted_count": 1,
        "policy_schema_version": "v",
        "results": [
            engine_result(
                "http://example.com/",
                "rendered",
                final_url="http://example.com/",
                discovered_links=(link,),
            )
        ],
    }
    if seed is not None:
        envelope["policy_manifest"] = seed
    return envelope


def _assert_map_manifest(
    seed: PolicyManifest | None, expected: list[PolicyDecision]
) -> tuple[PolicyManifest, SiteMapPayload]:
    payload = build_site_map(_link_envelope(seed=seed), host_policy=_DENIED_HOST_POLICY)
    assert payload["links"] == []
    manifest = PolicyManifest.model_validate(payload["policy_manifest"])
    assert manifest.decisions == expected
    return manifest, payload


def test_a_site_map_frontier_door_refusal_lands_in_the_payload_manifest():
    refused = _host_refusal()
    manifest, payload = _assert_map_manifest(None, [refused])
    assert SiteMapResponse.model_validate(payload).policy_manifest == manifest


def test_a_crawl_recorded_host_refusal_is_not_double_counted_during_map_assembly():
    refused = _host_refusal()
    seeded = PolicyManifest(decisions=[refused], decisions_truncated=False, decision_count=1)
    manifest, _payload = _assert_map_manifest(seeded, [refused])
    assert manifest == seeded


def test_a_malformed_ipv6_sitemap_url_records_the_closed_invalid_url_literal():
    envelope: ProducerEnvelope = {
        "request_id": "map-bad-ipv6",
        "submitted_count": 1,
        "policy_schema_version": "v",
        "results": [
            engine_result(
                "http://example.com/",
                "rendered",
                final_url="http://example.com/",
                diagnostics={
                    "robots": {"allowed": True, "evaluation": "allowed", "sitemaps": ["http://[::1"]},
                    "discovery": {"sitemap_urls": [], "feeds": []},
                },
            )
        ],
    }
    payload = build_site_map(envelope, host_policy=HostPolicy.unrestricted())
    manifest = PolicyManifest.model_validate(payload["policy_manifest"])
    expected = PolicyDecision(
        url="http://[::1", verdict="denied", rule=PolicyRule.EVIDENCE_INCOMPLETE, classification="invalid_url"
    )
    assert manifest.decisions == [expected]
    assert manifest.decisions[0].classification in refusal_literals()


async def test_a_robots_denied_map_seed_carries_the_crawl_manifest(monkeypatch):
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron.models.map_request import MapRequest
    from crawlutron.service import map_endpoint

    pages = {
        "/robots.txt": (200, "User-agent: *\nDisallow: /blocked-seed\n", "text/plain"),
        "/blocked-seed": (200, "<html>blocked seed</html>", "text/html"),
    }
    crawl = await crawled_results(
        pages,
        url="http://example.com/blocked-seed",
        limits={"max_depth": 0, "respect_robots": True},
    )
    expected = PolicyDecision(
        url="http://example.com/blocked-seed",
        verdict="denied",
        rule=PolicyRule.ROBOTS_DISALLOW,
        classification="robots_disallowed",
    )
    crawl_manifest = crawl["policy_manifest"]
    assert crawl_manifest is not None
    assert crawl_manifest.decisions == [expected]

    async def _execute(_payload, *, settings, shutdown_event):
        return crawl

    monkeypatch.setattr(map_endpoint, "execute_crawl", _execute)
    payload = await map_endpoint.map_site(
        MapRequest(url="http://example.com/blocked-seed"),
        settings=CrawlerSettings.from_mapping({}),
        shutdown_event=None,
    )
    manifest = PolicyManifest.model_validate(payload["policy_manifest"])
    assert manifest.decisions == [expected]
    assert manifest.decision_count == 1
