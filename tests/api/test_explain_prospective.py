"""F1 crawl forensics: prospective GET /v1/explain checks, refusals, and bounds."""

from __future__ import annotations

from typing import cast

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.vocabulary.limits import DEFAULT_HTTP_TIMEOUT_SECONDS, MAX_DISCOVERED_LINKS
from crawlutron.vocabulary.taxonomy import is_transient_classification
from safe_url.host_policy import HostPolicy
from tests._app_factory import serve_fresh_app
from tests._app_harnesses import mount_concurrency_tracker
from tests._async_harnesses import issue_key
from tests._explain_fixtures import (
    ADMITTED_URL,
    EXPLAIN_SERVICE_ROUTERS,
    explain_and_admit,
    get_json,
    install_robots_loader,
)
from tests._hostile_url_matrix import HOSTILE_URLS
from tests._quota_harness import service_client


async def _robots_prospective_body(
    monkeypatch, rules: tuple[tuple[bool, str], ...]
) -> tuple[list[tuple[str, int, object]], dict[str, object]]:
    """Run the prospective explain door with a recording robots loader; return calls and body."""
    calls: list[tuple[str, int, object]] = []
    install_robots_loader(monkeypatch, calls, rules=rules)
    async with serve_fresh_app() as (_, client):
        body = await get_json(client, "/v1/explain", {"url": ADMITTED_URL, "check_robots": True})
    return calls, body


async def test_admitted_url_explains_every_check_and_forecast():
    """Kills dropping the dedupe-unknown check, flipping would_fetch, and swapping scope_allows."""
    async with serve_fresh_app() as (_, client):
        body = await get_json(client, "/v1/explain", {"url": ADMITTED_URL})
    assert body["url"] == ADMITTED_URL
    assert body["canonical_url"] == ADMITTED_URL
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
    ("url", "classification"),
    [
        ("https:///no-host", "invalid_url"),
        ("ftp://example.com/x", "unsupported_scheme"),
        ("http://user:pass@example.com/", "userinfo_refused"),
    ],
)
async def test_refusal_matches_admit_verdict_and_carries_retryable(url, classification):
    """Kills forking the verdict table in the router (classification mismatch)."""
    async with serve_fresh_app() as (_, client):
        response, admitted = await explain_and_admit(client, url)
        explained = response.json()
    assert explained["would_fetch"] is False
    assert explained["refusal"] == {
        "classification": classification,
        "retryable": is_transient_classification(classification),
    }
    assert explained["refusal"]["classification"] == admitted["classification"]
    assert explained["strategy_forecast"]["url_admission"] == "refuse"


async def test_scope_refusal_when_scope_host_is_policy_denied(tmp_path):
    """Kills letting a policy-denied scope host escape as a 500 or pass the scope check."""
    settings = CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_DENIED_HOSTS": "blocked.test",
            "CRAWLUTRON_CACHE_DIR": str(tmp_path),
            "CRAWLUTRON_LOG_FILE": str(tmp_path / "crawlutron.log"),
        }
    )
    async with serve_fresh_app(settings=settings) as (_, client):
        body = await get_json(
            client,
            "/v1/explain",
            {"url": "https://example.com/keep/page", "scope": "https://blocked.test/"},
        )
    assert body["would_fetch"] is False
    assert body["refusal"] == {"classification": "scope_disallowed", "retryable": False}
    checks = {c["check"]: c for c in body["checks"]}
    assert checks["scope"]["verdict"] == "refused"
    assert checks["scope"]["detail"] == "out of scope"
    assert checks["url_admission"]["verdict"] == "pass"
    assert checks["host_policy"] == {
        "check": "host_policy",
        "verdict": "pass",
        "detail": "host allowed",
        "io": False,
    }
    assert body["strategy_forecast"] == {
        "url_admission": "allow",
        "host_policy": "allow",
        "scope": "refuse",
        "robots": "unknown",
        "capacity": "allow",
        "dedupe": "unknown",
    }


async def test_invalid_url_forecast_marks_unrun_dimensions_not_run():
    """Kills collapsing not_run forecast dimensions into unknown or allow."""
    async with serve_fresh_app() as (_, client):
        body = await get_json(client, "/v1/explain", {"url": "https:///no-host"})
    assert body["strategy_forecast"] == {
        "url_admission": "refuse",
        "host_policy": "not_run",
        "scope": "not_run",
        "robots": "unknown",
        "capacity": "allow",
        "dedupe": "unknown",
    }
    verdicts = {check["check"]: check for check in body["checks"]}
    assert verdicts["url_admission"]["verdict"] == "refused"
    assert verdicts["host_policy"]["verdict"] == "not_run"
    assert verdicts["scope"]["verdict"] == "not_run"


async def test_scope_refusal_comes_from_scope_allows():
    """Kills dropping scope_allows from the prospective verdict or always allowing scope."""
    async with serve_fresh_app() as (_, client):
        allowed = await get_json(
            client,
            "/v1/explain",
            {"url": "https://example.com/keep/page", "scope": "https://example.com/keep/"},
        )
        refused = await get_json(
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
        body = await get_json(
            client,
            "/v1/explain",
            {"url": ADMITTED_URL, "max_pages": 1, "occupied_pages": 1},
        )
    assert body["would_fetch"] is False
    assert body["refusal"] == {"classification": "capacity_exceeded", "retryable": True}
    capacity = {c["check"]: c for c in body["checks"]}["capacity"]
    assert capacity["verdict"] == "refused"
    assert capacity["detail"] == "page capacity exhausted"
    assert body["strategy_forecast"]["capacity"] == "refuse"


async def test_robots_opt_in_runs_shared_loader_and_marks_io(monkeypatch):
    """Kills always running robots, or hiding that the robots check performed I/O."""
    calls, body = await _robots_prospective_body(monkeypatch, rules=((False, "/"),))
    assert calls == [(ADMITTED_URL, DEFAULT_HTTP_TIMEOUT_SECONDS, HostPolicy.unrestricted())]
    assert body["would_fetch"] is False
    assert body["refusal"] == {"classification": "robots_disallowed", "retryable": False}
    robots_check = {c["check"]: c for c in cast(list[dict[str, object]], body["checks"])}["robots"]
    assert robots_check["verdict"] == "refused"
    assert robots_check["io"] is True
    assert cast(dict[str, object], body["strategy_forecast"])["robots"] == "refuse"


async def test_robots_allowed_positive_row_passes_and_marks_io(monkeypatch):
    """Kills refusing an allowed robots page or hiding that the robots check performed I/O."""
    calls, body = await _robots_prospective_body(monkeypatch, rules=((True, "/"),))
    assert len(calls) == 1
    assert calls[0] == (ADMITTED_URL, DEFAULT_HTTP_TIMEOUT_SECONDS, HostPolicy.unrestricted())
    assert body["would_fetch"] is True
    assert body["refusal"] is None
    robots_check = {c["check"]: c for c in cast(list[dict[str, object]], body["checks"])}["robots"]
    assert robots_check["verdict"] == "pass"
    assert robots_check["io"] is True
    assert robots_check["detail"] == "allowed by robots.txt"
    assert cast(dict[str, object], body["strategy_forecast"])["robots"] == "allow"


async def test_robots_opt_out_does_nothing(monkeypatch):
    """Kills always fetching robots.txt when check_robots is false."""
    from crawlutron.admission import explain_core

    async def _boom(*args, **kwargs):
        raise AssertionError("robots loaded without opt-in")

    monkeypatch.setattr(explain_core, "load_robots_rules", _boom)
    async with serve_fresh_app() as (_, client):
        body = await get_json(client, "/v1/explain", {"url": ADMITTED_URL})
    robots_check = {c["check"]: c for c in body["checks"]}["robots"]
    assert robots_check["verdict"] == "not_run"
    assert robots_check["io"] is False
    assert body["strategy_forecast"]["robots"] == "unknown"


@pytest.mark.parametrize("url", HOSTILE_URLS)
async def test_hostile_urls_never_raise_and_match_admit(url):
    """Kills letting a constructor refusal escape as a 500 or a truthy classification sweep."""
    async with serve_fresh_app() as (_, client):
        response, admitted = await explain_and_admit(client, url)
    assert response.status_code == 200, response.text
    body = response.json()
    if admitted["admitted"]:
        assert body["would_fetch"] is True
        assert body["refusal"] is None
    else:
        classification = admitted["classification"]
        assert isinstance(classification, str) and classification
        assert body["would_fetch"] is False
        assert body["refusal"] == {
            "classification": classification,
            "retryable": is_transient_classification(classification),
        }


async def test_robots_arm_is_metered_in_rest_and_pure_arm_is_free(tmp_path, monkeypatch):
    """Kills skipping the admission slot when check_robots=true or spending it when false."""
    fetched: list[tuple[str, int, object]] = []
    install_robots_loader(monkeypatch, fetched)
    async with service_client(tmp_path, routers=EXPLAIN_SERVICE_ROUTERS, with_results=True) as (
        client,
        _store,
        keys,
    ):
        secret = await issue_key(client, max_concurrency=1)
        record = await keys.averify_key(secret)
        assert record is not None
        tracker = mount_concurrency_tracker(client)
        await tracker.reserve(record.key_id, max_concurrency=1)
        refused = await client.get(
            "/v1/explain",
            params={"url": ADMITTED_URL, "check_robots": "true"},
            headers={"X-API-Key": secret},
        )
        assert refused.status_code == 429, refused.text
        assert refused.json()["code"] == "quota_exceeded"
        assert fetched == []
        pure = await client.get(
            "/v1/explain",
            params={"url": ADMITTED_URL, "check_robots": "false"},
            headers={"X-API-Key": secret},
        )
        assert pure.status_code == 200, pure.text
        assert fetched == []


def test_rest_and_model_share_the_forecast_page_bound():
    """Kills a hardcoded REST bound or a model bound that drifted from the limit constant."""
    from crawlutron.models.explain_request import ExplainRequest

    schema = ExplainRequest.model_json_schema()["properties"]
    assert schema["max_pages"]["maximum"] == MAX_DISCOVERED_LINKS
    assert schema["occupied_pages"]["maximum"] == MAX_DISCOVERED_LINKS


@pytest.mark.parametrize(
    ("value", "status"),
    [("0", 200), ("1999", 200), ("2000", 200), ("2001", 422), ("-1", 422), ("true", 422)],
)
async def test_forecast_page_boundaries_are_exact_in_rest(value, status):
    """Kills removing the model/query bound or letting a bool ride as an int."""
    async with serve_fresh_app() as (_, client):
        max_response = await client.get("/v1/explain", params={"url": ADMITTED_URL, "max_pages": value})
        occupied_response = await client.get(
            "/v1/explain", params={"url": ADMITTED_URL, "occupied_pages": value}
        )
    assert max_response.status_code == status, max_response.text
    assert occupied_response.status_code == status, occupied_response.text
    if status == 422:
        assert max_response.json()["code"] == "validation_error"
        assert occupied_response.json()["code"] == "validation_error"


@pytest.mark.parametrize(("scope", "status"), [("", 422), ("not://bad", 422), ("ftp://example.com/", 422)])
async def test_scope_boundaries_refuse_empty_and_malformed(scope, status):
    """Kills accepting an empty or malformed scope instead of 422."""
    async with serve_fresh_app() as (_, client):
        response = await client.get("/v1/explain", params={"url": ADMITTED_URL, "scope": scope})
    assert response.status_code == status, response.text
    assert response.json()["code"] == "validation_error"
