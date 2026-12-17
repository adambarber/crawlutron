"""The crawl ladder's policy decisions ride the envelope and trace, bounded and secret-free."""

from __future__ import annotations

from collections import deque
from contextlib import asynccontextmanager
from dataclasses import replace

from crawlutron.admission.admission import normalize_sitemap_candidates
from crawlutron.admission.admission_links import admit_discovered_links
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.discovered_link import DiscoveredLink
from crawlutron.models.json_value import JsonValue
from crawlutron.models.policy_manifest import (
    PolicyDecision,
    PolicyDecisionLog,
    PolicyManifest,
    PolicyRule,
)
from crawlutron.models.result_record import ProducerEnvelope
from crawlutron.models.trace_response import TraceResponse
from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
from crawlutron.orchestration.admission_stall import fail_remaining_frontier
from crawlutron.service.crawl_endpoint_cores import read_crawl_trace_record
from crawlutron.service.response_shaping import (
    EnvelopeOptions,
    arender_response_from_result,
    aunified_response_from_result,
    build_unified_crawl_response,
)
from crawlutron.storage.job_store import JobStatus
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, refusal_literals
from tests._admission_doubles import run_sync_batch
from tests._admission_runs import minimum_admission_run
from tests._crawl_runners import crawled_results
from tests._fetcher_factories import make_crawl_payload
from tests._recursive_harnesses import drive_recursive_crawl, make_crawl_task
from tests._render_producer import render_stub_request
from tests._result_builders import Spill, engine_result


async def _allow(url: NormalizedUrl) -> bool:
    return True


async def _degraded_robots(urls, *_args, **_kwargs):
    return [(False, None, True)] * len(urls)


async def _admit_links(links: list[str], *, host_policy: HostPolicy) -> PolicyManifest:
    log = PolicyDecisionLog()
    await admit_discovered_links(
        links,
        source_depth=0,
        max_depth=1,
        max_pages=10,
        known=set(),
        frontier=[],
        make_entry=lambda link: link,
        scope=None,
        want_document_bodies=False,
        respect_robots=False,
        robots_allows=_allow,
        robots_crawl_delay=None,
        commit_crawl_delay=lambda domain, delay: None,
        host_policy=host_policy,
        robots_timeout_seconds=1.0,
        decisions=log,
    )
    return log.manifest()


def _denied(url: str, rule: PolicyRule, classification: str | None = None) -> PolicyDecision:
    return PolicyDecision(url=url, verdict="denied", rule=rule, classification=classification)


def _manifest(out: ProducerEnvelope) -> PolicyManifest:
    manifest = out["policy_manifest"]
    assert manifest is not None
    return manifest


def _sole_decision(out: ProducerEnvelope) -> PolicyDecision:
    manifest = _manifest(out)
    assert len(manifest.decisions) == 1
    return manifest.decisions[0]


def _manifest_with(decision: PolicyDecision) -> PolicyManifest:
    return PolicyManifest(decisions=[decision], decisions_truncated=False, decision_count=1)


async def test_a_robots_disallowed_discovered_link_records_the_robots_rule():
    pages = {
        "/robots.txt": (200, "User-agent: *\nDisallow: /blocked-page\n", "text/plain"),
        "/": (
            200,
            '<html><body><a href="/open-page">open</a><a href="/blocked-page">closed</a></body></html>',
            "text/html",
        ),
        "/open-page": (200, "<html>open</html>", "text/html"),
        "/blocked-page": (200, "<html>closed</html>", "text/html"),
    }
    out = await crawled_results(pages, limits={"max_depth": 1, "max_pages": 10, "respect_robots": True})
    expected = _denied("http://example.com/blocked-page", PolicyRule.ROBOTS_DISALLOW, "robots_disallowed")
    assert expected in _manifest(out).decisions


async def test_a_robots_disallowed_seed_records_the_robots_rule():
    pages = {
        "/robots.txt": (200, "User-agent: *\nDisallow: /blocked-seed\n", "text/plain"),
        "/blocked-seed": (200, "<html>blocked seed</html>", "text/html"),
    }
    out = await crawled_results(
        pages, url="http://example.com/blocked-seed", limits={"max_depth": 0, "respect_robots": True}
    )
    expected = _denied("http://example.com/blocked-seed", PolicyRule.ROBOTS_DISALLOW, "robots_disallowed")
    assert _sole_decision(out) == expected


async def test_an_out_of_scope_link_records_the_scope_rule():
    pages = {
        "/": (
            200,
            '<html><body><a href="/inside/a">in</a><a href="/outside/b">out</a></body></html>',
            "text/html",
        ),
        "/inside/a": (200, "<html>in</html>", "text/html"),
        "/outside/b": (200, "<html>out</html>", "text/html"),
    }
    out = await crawled_results(
        pages, limits={"max_depth": 1, "max_pages": 10}, policy={"scope": "https://example.com/inside/"}
    )
    assert _denied("http://example.com/outside/b", PolicyRule.SCOPE) in _manifest(out).decisions


def test_out_of_scope_sitemap_candidates_record_the_scope_rule():
    log = PolicyDecisionLog()
    scope = NormalizedUrl("https://example.com/keep/", policy=HostPolicy.unrestricted())
    kept = NormalizedUrl("https://example.com/keep/a", policy=HostPolicy.unrestricted())
    dropped = NormalizedUrl("https://example.com/drop/b", policy=HostPolicy.unrestricted())
    admitted = normalize_sitemap_candidates([(kept, None), (dropped, None)], scope=scope, decisions=log)
    assert [url for url, _ in admitted] == [kept]
    assert log.manifest().decisions == [_denied("https://example.com/drop/b", PolicyRule.SCOPE)]


async def test_a_host_policy_refusal_records_the_hosts_denied_rule():
    manifest = await _admit_links(
        ["http://denied.example/x"], host_policy=HostPolicy.from_strings("", "denied.example")
    )
    assert manifest.decisions == [_denied("http://denied.example/x", PolicyRule.HOSTS_DENIED, "host_denied")]


async def test_a_host_allow_list_refusal_records_the_hosts_allowed_rule():
    manifest = await _admit_links(
        ["http://denied.example/x"], host_policy=HostPolicy.from_strings("allowed.example", "")
    )
    assert manifest.decisions == [
        _denied("http://denied.example/x", PolicyRule.HOSTS_ALLOWED, "host_not_allowed")
    ]


async def test_a_port_refusal_records_the_ports_denied_rule():
    manifest = await _admit_links(["http://example.com:6379/x"], host_policy=HostPolicy.unrestricted())
    assert manifest.decisions == [
        _denied("http://example.com:6379/x", PolicyRule.PORTS_DENIED, "port_denied")
    ]


async def test_a_port_allow_list_miss_records_the_ports_allowed_rule():
    manifest = await _admit_links(
        ["http://example.com:8080/x"],
        host_policy=HostPolicy.from_strings("", "", allowed_ports="80,443"),
    )
    assert manifest.decisions == [
        _denied("http://example.com:8080/x", PolicyRule.PORTS_ALLOWED, "port_not_allowed")
    ]


async def test_an_unmapped_refusal_records_evidence_incomplete():
    manifest = await _admit_links(["ftp://example.com/x"], host_policy=HostPolicy.unrestricted())
    assert manifest.decisions == [
        _denied("ftp://example.com/x", PolicyRule.EVIDENCE_INCOMPLETE, "unsupported_scheme")
    ]


async def test_a_site_map_frontier_door_refusal_lands_in_the_payload_manifest():
    from crawlutron.models.site_map_response import SiteMapResponse
    from crawlutron.service.site_map import build_site_map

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
    payload = build_site_map(envelope, host_policy=HostPolicy.from_strings("", "denied.example"))
    assert payload["links"] == []
    manifest = PolicyManifest.model_validate(payload["policy_manifest"])
    assert manifest.decisions == [_denied("http://denied.example/x", PolicyRule.HOSTS_DENIED, "host_denied")]
    assert SiteMapResponse.model_validate(payload).policy_manifest == manifest


async def test_a_malformed_ipv6_sitemap_url_records_the_closed_invalid_url_literal():
    from crawlutron.service.site_map import build_site_map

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
    assert manifest.decisions == [_denied("http://[::1", PolicyRule.EVIDENCE_INCOMPLETE, "invalid_url")]
    assert manifest.decisions[0].classification in refusal_literals()


async def test_a_lane_less_grant_records_admission_stalled_decisions(monkeypatch):
    @asynccontextmanager
    async def _lane_less_grant(governor, want_http, want_browser):
        yield (0, 0)

    monkeypatch.setattr("crawlutron.orchestration.request_pipeline.kernel_admit", _lane_less_grant)
    envelope = await run_sync_batch(monkeypatch, n_urls=2, policy={"limits": {"max_depth": 0}})
    manifest = _manifest(envelope)
    assert [decision.rule for decision in manifest.decisions] == [PolicyRule.ADMISSION_STALLED] * 2
    assert {decision.classification for decision in manifest.decisions} == {"admission_stalled"}


async def test_a_recursive_stall_records_admission_stalled_decisions():
    job = make_crawl_task(0, "stalled")
    run, _state, _admission = minimum_admission_run([job], http_quota=1, browser_quota=0)
    run = replace(run, spill=Spill())
    await fail_remaining_frontier(run, deque([(0, job)]))
    expected = _denied("http://stalled/page0", PolicyRule.ADMISSION_STALLED, "admission_stalled")
    assert run.decisions.manifest().decisions == [expected]


async def test_a_degraded_robots_check_records_admission_stalled_not_a_denial(monkeypatch):
    monkeypatch.setattr("crawlutron.orchestration.recursive.gather_robots_decisions", _degraded_robots)
    monkeypatch.setattr("crawlutron.orchestration.recursive.requeue_transient", lambda *a, **k: False)

    async def worker(job):
        return engine_result(job.normalized_url, "rendered")

    log = PolicyDecisionLog()
    await drive_recursive_crawl(
        [make_crawl_task(0, "stalled")],
        worker,
        allows=_allow,
        respect_robots=True,
        max_depth=2,
        decisions=log,
    )
    expected = _denied("http://stalled/page0", PolicyRule.ADMISSION_STALLED, "admission_stalled")
    assert log.manifest().decisions == [expected]


async def test_a_degraded_seed_robots_check_records_admission_stalled(monkeypatch):
    monkeypatch.setattr("crawlutron.orchestration.request_pipeline.gather_robots_decisions", _degraded_robots)
    pages = {"/": (200, "<html>home</html>", "text/html")}
    out = await crawled_results(pages, limits={"max_depth": 0, "respect_robots": True})
    expected = _denied("http://example.com/", PolicyRule.ADMISSION_STALLED, "admission_stalled")
    assert _sole_decision(out) == expected


async def test_new_manifest_flows_via_envelope_options_and_survives_the_trace():
    manifest = _manifest_with(
        _denied("http://example.com/private", PolicyRule.ROBOTS_DISALLOW, "robots_disallowed")
    )
    response = build_unified_crawl_response(
        [], options=EnvelopeOptions(request_id="r", policy_schema_version="v", policy_manifest=manifest)
    )
    assert response.policy_manifest == manifest
    stored = response.model_dump(mode="json")
    assert TraceResponse.model_validate(stored).policy_manifest == manifest


async def test_a_producer_envelope_manifest_reaches_the_unified_response_and_trace():
    manifest = _manifest_with(_denied("http://example.com/private", PolicyRule.SCOPE))
    envelope: ProducerEnvelope = {
        "request_id": "r",
        "submitted_count": 0,
        "policy_schema_version": "v",
        "results": [],
        "policy_manifest": manifest,
    }
    response = await aunified_response_from_result(envelope)
    assert response.policy_manifest == manifest
    assert TraceResponse.model_validate(response.model_dump(mode="json")).policy_manifest == manifest


def test_a_legacy_envelope_without_a_manifest_still_validates():
    legacy = {
        "request_id": "old",
        "submitted_count": 0,
        "policy_schema_version": "v",
        "success": True,
        "results": [],
    }
    assert UnifiedCrawlResponse.model_validate(legacy).policy_manifest is None
    assert TraceResponse.model_validate({"request_id": "old", "results": []}).policy_manifest is None


async def test_a_stored_dump_keeps_its_manifest_through_the_trace_door(job_store):
    manifest = _manifest_with(
        _denied("http://example.com/private", PolicyRule.ROBOTS_DISALLOW, "robots_disallowed")
    )
    envelope = UnifiedCrawlResponse.model_validate(
        {
            "request_id": "crawl_manifest",
            "submitted_count": 0,
            "policy_schema_version": "v",
            "success": True,
            "results": [],
            "policy_manifest": manifest.model_dump(mode="json"),
        }
    )
    await job_store.acreate_single_shot("crawl_manifest", "http://example.com/", {})
    job = await job_store.aload("crawl_manifest")
    job.results = [envelope.model_dump(mode="json")]
    await job_store.asave(job)
    await job_store.aset_status("crawl_manifest", JobStatus.COMPLETED, expected=JobStatus.PENDING)

    trace = await read_crawl_trace_record("crawl_manifest", job_store, None)
    assert trace.policy_manifest == manifest


async def test_manifest_json_carries_no_policy_header_or_cookie_secret():
    header_secret = "dummy-h"
    cookie_secret = "dummy-c"
    policy_record: dict[str, JsonValue] = {
        "headers": {"X-Audit-Probe": header_secret},
        "request_profile": {
            "cookie_jar": "session",
            "cookies": {"example.com": {"session": cookie_secret}},
        },
    }
    serialized_policy = CrawlPolicy.model_validate(policy_record).model_dump_json()
    assert header_secret in serialized_policy
    assert cookie_secret in serialized_policy
    pages = {
        "/robots.txt": (200, "User-agent: *\nDisallow: /secret\n", "text/plain"),
        "/": (200, '<html><body><a href="/secret">s</a></body></html>', "text/html"),
        "/secret": (200, "<html>s</html>", "text/html"),
    }
    out = await crawled_results(
        pages,
        limits={"max_depth": 1, "max_pages": 10, "respect_robots": True},
        policy=policy_record,
    )
    manifest = _manifest(out)
    assert manifest.decisions, "the secret check must not pass vacuously on an empty manifest"
    manifest_json = manifest.model_dump_json()
    assert header_secret not in manifest_json
    assert cookie_secret not in manifest_json


async def test_render_robots_refusal_lands_in_the_rendered_manifest(monkeypatch):
    import crawlutron.service.render as render_mod
    from tests._fetch_doubles import FetcherDouble

    robots = (200, "User-agent: *\nDisallow: /secret\n", "text/plain")
    home = (200, b"<html><body>ok</body></html>", "text/html")
    monkeypatch.setattr(
        render_mod,
        "default_http_fetcher",
        FetcherDouble(lambda url, _sent_headers, *_: robots if "/robots.txt" in url.raw else home),
    )
    envelope = await render_stub_request(
        {"url": "http://render-manifest.test/secret", "options": {"respect_robots": True}}
    )
    rendered = await arender_response_from_result(envelope)
    expected = _denied("http://render-manifest.test/secret", PolicyRule.ROBOTS_DISALLOW, "robots_disallowed")
    assert rendered.policy_manifest is not None
    assert rendered.policy_manifest.decisions == [expected]


async def test_a_refused_request_url_stays_422_without_a_manifest(async_client):
    response = await async_client.post("/v1/crawl", json=make_crawl_payload("ftp://example.com/"))
    assert response.status_code == 422, response.text
    assert "policy_manifest" not in response.json()


async def test_render_deadline_artifact_records_admission_stalled_not_robots(monkeypatch):
    import crawlutron.service.render as render_mod

    async def degraded(urls, *_args, **_kwargs):
        return [(False, None, True)] * len(urls)

    monkeypatch.setattr(render_mod, "gather_robots_decisions", degraded)
    envelope = await render_stub_request(
        {"url": "http://render-degraded.test/page", "options": {"respect_robots": True}}
    )
    result = envelope["results"][0]
    assert result.classification == "admission_stalled"
    assert result.error == "robots_txt_unreachable"
    rendered = await arender_response_from_result(envelope)
    expected = _denied("http://render-degraded.test/page", PolicyRule.ADMISSION_STALLED, "admission_stalled")
    assert rendered.policy_manifest is not None
    assert rendered.policy_manifest.decisions == [expected]
