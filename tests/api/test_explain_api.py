"""F1 crawl forensics: prospective explain + owner-scoped retrospective explain."""

from __future__ import annotations

import json

import pytest

from crawlutron.models.policy_manifest import PolicyManifest
from crawlutron.storage.job_store import JobStatus
from crawlutron_rest.api.explain_router import router as explain_router
from crawlutron_rest.api.keys_router import router as keys_router
from crawlutron_rest.api.mcp_router import router as mcp_router
from tests._app_factory import serve_fresh_app
from tests._app_harnesses import mount_concurrency_tracker
from tests._async_harnesses import issue_key
from tests._quota_harness import service_client

_ADMITTED_URL = "https://example.com/a"


async def _get_json(client, path: str, params: dict[str, object] | None = None):
    response = await client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def test_admitted_url_explains_every_check_and_forecast():
    """Kills dropping the dedupe-unknown check, flipping would_fetch, and swapping scope_allows."""
    async with serve_fresh_app() as (_, client):
        body = await _get_json(client, "/v1/explain", {"url": _ADMITTED_URL})
    assert body["url"] == _ADMITTED_URL
    assert body["canonical_url"] == _ADMITTED_URL
    assert body["would_fetch"] is True
    assert body["refusal"] is None
    assert [check["check"] for check in body["checks"]] == [
        "url_admission",
        "host_policy",
        "scope",
        "robots",
        "capacity",
        "dedupe",
    ]
    verdicts = {check["check"]: check["verdict"] for check in body["checks"]}
    assert verdicts == {
        "url_admission": "pass",
        "host_policy": "pass",
        "scope": "pass",
        "robots": "not_run",
        "capacity": "pass",
        "dedupe": "unknown",
    }
    assert body["checks"][5]["detail"] == "unknown at query time (caller-owned frontier)"
    assert body["strategy_forecast"] == {
        "url_admission": "allow",
        "host_policy": "allow",
        "scope": "allow",
        "robots": "unknown",
        "capacity": "allow",
        "dedupe": "unknown",
    }


@pytest.mark.parametrize(
    ("url", "classification", "retryable"),
    [
        ("https:///no-host", "invalid_url", False),
        ("ftp://example.com/x", "unsupported_scheme", False),
        ("http://user:pass@example.com/", "userinfo_refused", False),
    ],
)
async def test_refusal_matches_admit_verdict_and_carries_retryable(url, classification, retryable):
    """Kills forking the verdict table in the router (classification mismatch)."""
    async with serve_fresh_app() as (_, client):
        explained = await _get_json(client, "/v1/explain", {"url": url})
        admitted = (await client.post("/v1/admit", json={"url": url})).json()
    assert explained["would_fetch"] is False
    assert explained["refusal"] == {"classification": classification, "retryable": retryable}
    assert explained["refusal"]["classification"] == admitted["classification"]
    assert explained["strategy_forecast"]["url_admission"] == "refuse"


async def test_scope_refusal_comes_from_scope_allows():
    """Kills dropping scope_allows from the prospective verdict or always allowing scope."""
    async with serve_fresh_app() as (_, client):
        allowed = await _get_json(
            client,
            "/v1/explain",
            {"url": "https://example.com/keep/page", "scope": "https://example.com/keep/"},
        )
        refused = await _get_json(
            client,
            "/v1/explain",
            {"url": "https://example.com/other", "scope": "https://example.com/keep/"},
        )
    assert allowed["would_fetch"] is True
    assert {c["check"]: c["verdict"] for c in allowed["checks"]}["scope"] == "pass"
    assert refused["would_fetch"] is False
    assert refused["refusal"] == {"classification": "scope_disallowed", "retryable": False}
    scope_check = {c["check"]: c for c in refused["checks"]}["scope"]
    assert scope_check["verdict"] == "refused"
    assert scope_check["detail"] == "out of scope"
    assert refused["strategy_forecast"]["scope"] == "refuse"


async def test_capacity_refusal_comes_from_remaining_page_capacity():
    """Kills dropping remaining_page_capacity so an exhausted page cap still allows the fetch."""
    async with serve_fresh_app() as (_, client):
        body = await _get_json(
            client,
            "/v1/explain",
            {"url": _ADMITTED_URL, "max_pages": 1, "occupied_pages": 1},
        )
    assert body["would_fetch"] is False
    assert body["refusal"] == {"classification": "capacity_exceeded", "retryable": True}
    capacity = {c["check"]: c for c in body["checks"]}["capacity"]
    assert capacity["verdict"] == "refused"
    assert capacity["detail"] == "page capacity exhausted"
    assert body["strategy_forecast"]["capacity"] == "refuse"


async def test_robots_opt_in_runs_shared_loader_and_marks_io(monkeypatch):
    """Kills always running robots, or hiding that the robots check performed I/O."""
    from crawlutron.admission import explain_core
    from crawlutron.transport.robots import RobotsRules, load_robots_rules
    from crawlutron.vocabulary.robots import RobotsSource

    assert explain_core.load_robots_rules is load_robots_rules
    calls: list[object] = []

    async def _loader(target, fetcher, timeout_seconds, *, fetch_and_decode=None, policy=None):
        calls.append(target.raw)
        return RobotsRules([(False, "/")], [], None, RobotsSource.policy)

    monkeypatch.setattr(explain_core, "load_robots_rules", _loader)
    async with serve_fresh_app() as (_, client):
        body = await _get_json(client, "/v1/explain", {"url": _ADMITTED_URL, "check_robots": True})
    assert calls == [_ADMITTED_URL]
    assert body["would_fetch"] is False
    assert body["refusal"] == {"classification": "robots_disallowed", "retryable": False}
    robots_check = {c["check"]: c for c in body["checks"]}["robots"]
    assert robots_check["verdict"] == "refused"
    assert robots_check["io"] is True
    assert body["strategy_forecast"]["robots"] == "refuse"


async def test_robots_opt_out_does_nothing(monkeypatch):
    """Kills always fetching robots.txt when check_robots is false."""
    from crawlutron.admission import explain_core

    async def _boom(*args, **kwargs):
        raise AssertionError("robots loaded without opt-in")

    monkeypatch.setattr(explain_core, "load_robots_rules", _boom)
    async with serve_fresh_app() as (_, client):
        body = await _get_json(client, "/v1/explain", {"url": _ADMITTED_URL})
    robots_check = {c["check"]: c for c in body["checks"]}["robots"]
    assert robots_check["verdict"] == "not_run"
    assert robots_check["io"] is False
    assert body["strategy_forecast"]["robots"] == "unknown"


async def test_hostile_urls_never_raise(monkeypatch):
    """Kills letting a constructor refusal escape the explain door as a 500."""
    hostile = [
        "http://[::1",
        "http://example.com:abc/",
        "http://exa mple.com/",
        "http://user:pass@example.com/",
    ]
    async with serve_fresh_app() as (_, client):
        for url in hostile:
            response = await client.get("/v1/explain", params={"url": url})
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["would_fetch"] is False
            assert body["refusal"]["classification"]


async def test_robots_arm_is_metered_in_rest_and_pure_arm_is_free(tmp_path, monkeypatch):
    """Kills skipping the admission slot when check_robots=true or spending it when false."""
    from crawlutron.admission import explain_core
    from crawlutron.transport.robots import RobotsRules
    from crawlutron.vocabulary.robots import RobotsSource

    fetched: list[str] = []

    async def _loader(target, fetcher, timeout_seconds, *, fetch_and_decode=None, policy=None):
        fetched.append(target.raw)
        return RobotsRules([], [], None, RobotsSource.policy)

    monkeypatch.setattr(explain_core, "load_robots_rules", _loader)
    routers = {"explain": explain_router, "keys": keys_router, "mcp": mcp_router}
    async with service_client(tmp_path, routers=routers, with_results=True) as (client, _store, keys):
        secret = await issue_key(client, max_concurrency=1)
        record = await keys.averify_key(secret)
        assert record is not None
        tracker = mount_concurrency_tracker(client)
        await tracker.reserve(record.key_id, max_concurrency=1)
        refused = await client.get(
            "/v1/explain",
            params={"url": _ADMITTED_URL, "check_robots": "true"},
            headers={"X-API-Key": secret},
        )
        assert refused.status_code == 429, refused.text
        assert refused.json()["code"] == "quota_exceeded"
        assert fetched == []
        pure = await client.get(
            "/v1/explain",
            params={"url": _ADMITTED_URL, "check_robots": "false"},
            headers={"X-API-Key": secret},
        )
        assert pure.status_code == 200, pure.text
        assert fetched == []


def _page_record(
    url: str,
    *,
    classification: str = "rendered",
    status: str = "success",
    extraction_ms: int = 12,
    pinned_ip: str = "203.0.113.7",
) -> dict[str, object]:
    return {
        "original_url": url,
        "normalized_url": url,
        "final_url": url,
        "status": status,
        "classification": classification,
        "selected_strategy": "HTTP_DECLARED_CRAWLER",
        "attempted_strategies": [
            {
                "strategy": "HTTP_DECLARED_CRAWLER",
                "status": status,
                "classification": classification,
                "http_status": 200 if status == "success" else None,
                "content_type": "text/html",
                "elapsed_ms": 9,
                "error": None,
            }
        ],
        "diagnostics": {"extraction_ms": extraction_ms, "pinned_ip": pinned_ip},
        "error": None,
    }


async def _seed_job(
    job_store,
    request_id: str,
    pages: list[dict[str, object]],
    *,
    owner: str = "",
    status: JobStatus = JobStatus.COMPLETED,
    manifest: dict[str, object] | None = None,
    stats: dict[str, int] | None = None,
) -> None:
    await job_store.acreate_single_shot(
        request_id,
        _ADMITTED_URL,
        {"limits": {"max_pages": 7, "max_depth": 3, "max_discovered_links": 11}},
        owner=owner,
    )
    job = await job_store.aload(request_id)
    envelope: dict[str, object] = {
        "request_id": request_id,
        "submitted_count": len(pages),
        "policy_schema_version": "",
        "success": True,
        "results": pages,
        "policy_manifest": manifest,
    }
    job.results = [envelope]
    if stats:
        job.stats.update(stats)
    await job_store.asave(job)
    if status is not JobStatus.PENDING:
        await job_store.aset_status(request_id, status, expected=JobStatus.PENDING)


async def _seed_forensics_job(job_store) -> None:
    manifest = {
        "decisions": [
            {
                "url": "https://blocked.test/x",
                "verdict": "denied",
                "rule": "hosts.denied",
                "classification": "host_denied",
            }
        ],
        "decisions_truncated": False,
        "decision_count": 1,
    }
    await _seed_job(
        job_store,
        "crawl_forensics",
        [
            _page_record("https://93.184.216.34/a", extraction_ms=12, pinned_ip="203.0.113.7"),
            _page_record(
                "https://blocked.test/x",
                classification="host_denied",
                status="disallowed",
                extraction_ms=0,
                pinned_ip="203.0.113.8",
            ),
        ],
        manifest=manifest,
        stats={
            "total_discovered": 5,
            "total_crawled": 2,
            "total_failed": 1,
            "cap_truncated": 1,
            "cap_frontier": 0,
            "cap_overcommitted": 3,
        },
    )


async def test_retrospective_run_reports_pages_attempts_pins_extraction_and_caps():
    """Kills leaking a raw pinned IP, dropping extraction_ms, and dropping caps accounting."""
    async with serve_fresh_app() as (app, client):
        await _seed_forensics_job(app.state.job_store)
        body = await _get_json(client, "/v1/explain/crawl_forensics")
    assert body["request_id"] == "crawl_forensics"
    assert body["total_pages"] == 2
    assert body["offset"] == 0
    assert body["limit"] == 20
    assert body["next_offset"] is None
    first, second = body["pages"]
    assert first["classification"] == "rendered"
    assert first["address_class"] == "public"
    assert first["extraction_ms"] == 12
    assert first["admission"] == {"admitted": True, "classification": None, "rule": None}
    assert first["attempts"][0]["elapsed_ms"] == 9
    assert first["attempts"][0]["address_class"] == "public"
    assert second["admission"] == {
        "admitted": False,
        "classification": "host_denied",
        "rule": "hosts.denied",
    }
    assert second["address_class"] == "not-an-address"
    assert body["caps"] == {
        "recorded": True,
        "max_pages": 7,
        "max_depth": 3,
        "max_discovered_links": 11,
        "total_discovered": 5,
        "total_crawled": 2,
        "total_failed": 1,
        "cap_truncated": True,
        "cap_frontier": False,
        "cap_overcommitted": 3,
    }
    assert body["policy_manifest"]["decision_count"] == 1
    raw = json.dumps(body)
    assert "203.0.113.7" not in raw and "203.0.113.8" not in raw


async def test_retrospective_run_is_size_capped_and_paginated():
    """Kills returning the whole record on every page or misreporting next_offset."""
    pages = [_page_record(f"https://example.com/{index}") for index in range(3)]
    async with serve_fresh_app() as (app, client):
        await _seed_job(app.state.job_store, "crawl_pages", pages)
        first = await _get_json(client, "/v1/explain/crawl_pages", {"limit": 1, "offset": 0})
        last = await _get_json(client, "/v1/explain/crawl_pages", {"limit": 1, "offset": 2})
        beyond = await _get_json(client, "/v1/explain/crawl_pages", {"limit": 1, "offset": 9})
    assert first["total_pages"] == 3 and first["limit"] == 1
    assert [page["original_url"] for page in first["pages"]] == ["https://example.com/0"]
    assert first["next_offset"] == 1
    assert last["next_offset"] is None
    assert last["pages"][0]["original_url"] == "https://example.com/2"
    assert beyond["pages"] == [] and beyond["next_offset"] is None


async def test_retrospective_owner_scoping_and_404_202_parity(tmp_path):
    """Kills owner filtering drift: foreign and unknown ids answer the replay door's 404."""
    routers = {"explain": explain_router, "keys": keys_router, "mcp": mcp_router}
    async with service_client(tmp_path, routers=routers, with_results=True) as (
        client,
        job_store,
        keys,
    ):
        owner_secret = await issue_key(client)
        foreign_secret = await issue_key(client)
        record = await keys.averify_key(owner_secret)
        assert record is not None
        await _seed_job(job_store, "crawl_owned", [_page_record(_ADMITTED_URL)], owner=record.key_id)
        owned = await client.get("/v1/explain/crawl_owned", headers={"X-API-Key": owner_secret})
        assert owned.status_code == 200, owned.text
        foreign = await client.get("/v1/explain/crawl_owned", headers={"X-API-Key": foreign_secret})
        replay_foreign = await client.get("/v1/crawl/crawl_owned", headers={"X-API-Key": foreign_secret})
        assert foreign.status_code == replay_foreign.status_code == 404
        assert foreign.json()["code"] == replay_foreign.json()["code"] == "not_found"
        unknown = await client.get("/v1/explain/crawl_missing")
        assert unknown.status_code == 404 and unknown.json()["code"] == "not_found"
        await _seed_job(
            job_store,
            "crawl_running",
            [],
            owner=record.key_id,
            status=JobStatus.PENDING,
        )
        running = await client.get("/v1/explain/crawl_running", headers={"X-API-Key": owner_secret})
        assert running.status_code == 202, running.text
        assert running.json()["code"] == "pending"


async def test_retrospective_admission_refusal_from_diagnostics_and_status():
    """Kills dropping admission_refusal diagnostics or admission classification fallback."""
    page = _page_record(
        "https://example.com/stalled",
        classification="admission_stalled",
        status="failed",
        extraction_ms=0,
    )
    page["diagnostics"] = {"admission_refusal": "oversize", "extraction_ms": 0}
    async with serve_fresh_app() as (app, client):
        await _seed_job(app.state.job_store, "crawl_stalled", [page])
        body = await _get_json(client, "/v1/explain/crawl_stalled")
    admission = body["pages"][0]["admission"]
    assert admission == {
        "admitted": False,
        "classification": "oversize",
        "rule": "admission.stalled",
    }
    assert body["pages"][0]["extraction_ms"] == 0


async def test_retrospective_refusal_classification_without_manifest():
    """Kills treating a stored invalid_url page as admitted."""
    page = _page_record(
        "https://example.com/bad", classification="invalid_url", status="disallowed", extraction_ms=0
    )
    async with serve_fresh_app() as (app, client):
        await _seed_job(app.state.job_store, "crawl_invalid", [page])
        body = await _get_json(client, "/v1/explain/crawl_invalid")
    assert body["pages"][0]["admission"] == {
        "admitted": False,
        "classification": "invalid_url",
        "rule": "evidence_incomplete",
    }


def test_manifest_type_is_usable():
    """Keeps the manifest import live for the typed model contract tests."""
    manifest = PolicyManifest()
    assert manifest.decision_count == 0


async def test_real_crawl_records_extraction_ms_in_diagnostics(async_client, base_url):
    """Kills dropping extraction_ms from the crawl result diagnostics."""
    from tests._assertions import completed_crawl, wire_member, wire_result
    from tests._fetcher_factories import make_crawl_payload

    crawled = await completed_crawl(async_client, make_crawl_payload(base_url))
    diagnostics = wire_member(wire_result(crawled, 0), "diagnostics")
    extraction_ms = diagnostics["extraction_ms"]
    assert isinstance(extraction_ms, int) and extraction_ms >= 0
