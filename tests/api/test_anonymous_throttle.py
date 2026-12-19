"""Anonymous IP-bucket metering (#668): the rate-limit law over the unguarded surfaces -- every ex-exempt
GET, the docs GETs, /mcp anonymous traffic, the route-miss oracle, and any response with no matched route
-- one request-stage unit each.
"""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import Request
from starlette.responses import Response

from crawlutron.storage.caller_key_store import CallerKeyStore
from crawlutron_mcp.constants import THROTTLED
from crawlutron_rest.api.anonymous_meter_middleware import throttle_anonymous_surfaces
from crawlutron_rest.api.throttle import ANON_MAX_REQUESTS, Throttle, shared_throttle


def _app_client() -> httpx.AsyncClient:
    from tests._app_factory import service_app

    transport = httpx.ASGITransport(app=service_app())
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def _admin_app_settings():
    """Admin-app settings with cache and log confined to the suite scratch dir."""
    from crawlutron.config.settings import CrawlerSettings

    scratch = Path(os.environ["CRAWLUTRON_CACHE_DIR"]).resolve()
    return CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_CACHE_DIR": str(scratch),
            "CRAWLUTRON_LOG_FILE": str(scratch / "anonymous_throttle.log"),
            "CRAWLUTRON_KEY_ADMIN_TOKEN": "test-admin-token",
        }
    )


@asynccontextmanager
async def _admin_app_client() -> AsyncGenerator[tuple[httpx.AsyncClient, CallerKeyStore]]:
    """Test app with admin token, stores closed on teardown.

    Yields ``(client, key_store)``; callers that do not need the store
    ignore the second element.
    """
    from crawlutron.service.store_shutdown import close_app_stores
    from tests._app_factory import checked_create_app

    app = checked_create_app(_admin_app_settings())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        try:
            yield client, app.state.caller_key_store
        finally:
            await close_app_stores(app)


async def test_admin_app_client_keeps_paths_in_scratch():
    """#2456: admin-app settings and app build keep cache/log under scratch, not repo roots."""
    from tests._app_factory import assert_settings_point_at, repo_artifact_snapshot

    scratch = Path(os.environ["CRAWLUTRON_CACHE_DIR"]).resolve()
    settings = _admin_app_settings()
    assert_settings_point_at(settings, cache_dir=scratch, log_file=scratch / "anonymous_throttle.log")
    before = repo_artifact_snapshot()
    async with _admin_app_client() as (_, _):
        pass
    assert repo_artifact_snapshot() == before, "admin app build touched repo cache/logs"


async def test_docs_served_and_metered():
    """/docs answers within budget and 429s past it -- "it's just static docs"
    is not an exemption (the rate-limit law)."""
    process_state_reset()
    async with _app_client() as client:
        ok = await client.get("/docs")
        assert ok.status_code == 200
        for _ in range(ANON_MAX_REQUESTS):
            await client.get("/redoc")
        refused = await client.get("/docs")
        assert refused.status_code == 429
        body = refused.json()
        assert body["code"] == "anonymous_throttled", body


async def test_mcp_anonymous_metered():
    """/mcp anonymous traffic meters through the IP bucket (JSON-RPC refusal),
    and #929 closes the header-presence skip: a presented credential no longer
    exempts /mcp -- every /mcp request meters per remote-IP before auth."""
    process_state_reset()
    async with _app_client() as client:
        for _ in range(ANON_MAX_REQUESTS):
            await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        refused = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert refused.status_code == 429
        error = refused.json()["error"]
        assert error["code"] == THROTTLED
        assert error["data"] == {"code": "throttled"}


def _assert_anonymous_throttle(refused: httpx.Response, path: str) -> None:
    """The anonymous refusal names its window and keeps the surface's shape:
    JSON-RPC error code on /mcp, envelope code elsewhere."""
    body = refused.json()
    if path == "/mcp":
        error = body["error"]
        assert error["code"] == THROTTLED
        assert error["data"] == {"code": "throttled"}
    else:
        assert body["code"] == "anonymous_throttled"
    assert refused.headers.get("retry-after") == "60"


@pytest.mark.parametrize("method,path", [("POST", "/mcp"), ("GET", "/docs")])
async def test_throttled_response_carries_retry_after(method: str, path: str):
    """Every anonymous 429 names its pacing window (#775): whether the /mcp
    THROTTLED shape or the envelope, the client sees Retry-After: 60 rather
    than a blind-retry guess."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"} if path == "/mcp" else None
    process_state_reset()

    async def get_response(client: httpx.AsyncClient) -> httpx.Response:
        return await client.request(method, path, json=body)

    async with _app_client() as client:
        for _ in range(ANON_MAX_REQUESTS):
            await get_response(client)
        refused = await get_response(client)
        assert refused.status_code == 429
        _assert_anonymous_throttle(refused, path)


def process_state_reset() -> None:
    from crawlutron.runtime import process_state

    process_state.reset_all_process_state()


async def _assert_next_unit_refuses(client: httpx.AsyncClient) -> None:
    """The one-unit probe tail: the next request refuses with the envelope."""
    refused = await client.get("/health")
    assert refused.status_code == 429, "the rejection must have consumed one unit"
    assert refused.json()["code"] == "anonymous_throttled"


async def _fill_baseline(client: httpx.AsyncClient) -> None:
    """Consume MAX-1 anonymous units so a probe burns exactly one more."""
    for _ in range(ANON_MAX_REQUESTS - 1):
        await client.get("/health")


async def test_404_route_miss_is_metered_and_carries_both_discovery_links():
    """The 404 oracle is metered: the second burst past the anonymous budget
    429s, and within budget the details carry BOTH discovery doors."""
    process_state_reset()
    async with _app_client() as client:
        first = await client.get("/v1/definitely-not-a-route")
        assert first.status_code == 404
        assert first.json()["details"] == {
            "capabilities": "/.well-known/crawler-service",
            "docs": "/docs",
        }
        for _ in range(ANON_MAX_REQUESTS):
            await client.get("/v1/definitely-not-a-route")
        refused = await client.get("/v1/definitely-not-a-route")
        assert refused.status_code == 429
        assert refused.json()["code"] == "anonymous_throttled"


async def test_conforming_404s_keep_their_exact_shape():
    """Unknown RESOURCE 404s (job/key) keep their existing envelope byte-shape;
    only the route-miss evolved."""
    process_state_reset()
    async with _app_client() as client:
        resp = await client.get("/v1/jobs/some-other-unknown-job")
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"
        assert resp.json()["details"] == {}


async def test_405_route_miss_is_metered_and_shape_unchanged_within_budget():
    """F4 widened law (old pin: 405 shape only, metering unpinned -- the enumeration-oracle gap): a 405 on a
    known route keeps its exact envelope shape within budget AND meters -- over budget the refusal is the
    JSON-RPC THROTTLED-shaped envelope here (REST surface).
    """
    process_state_reset()
    async with _app_client() as client:
        resp = await client.post("/health")
        assert resp.status_code == 405
        assert resp.json()["details"] == {"status_code": 405}
        for _ in range(ANON_MAX_REQUESTS):
            await client.post("/health")
        refused = await client.post("/health")
        assert refused.status_code == 429
        assert refused.json()["code"] == "anonymous_throttled"


@pytest.mark.parametrize(
    "path",
    [
        "/health",
        "/ready",
        "/.well-known/crawler-service",
        "/v1/capabilities",
        "/v1/agent-hints",
        "/openapi.json",
    ],
)
async def test_every_exempt_get_is_metered(path):
    """F1: the five exempt GETs have no free surfaces -- over budget each
    refuses with the envelope, within budget each answers normally."""
    process_state_reset()
    async with _app_client() as client:
        first = await client.get(path)
        assert first.status_code == 200, path
        for _ in range(ANON_MAX_REQUESTS):
            await client.get(path)
        refused = await client.get(path)
        assert refused.status_code == 429, path
        assert refused.json()["code"] == "anonymous_throttled", path


async def test_healthcheck_hits_consume_the_same_ip_budget():
    """Owner ruling option (a): /health and /ready meter on the SAME per-IP anonymous budget as everything
    else -- measured cadence 2 hits/window = 1.7% of 120, no collision, no ratchet row. A healthcheck from
    a busy host IP shares that host's budget: the law, never a shadow exemption.
    """
    process_state_reset()
    async with _app_client() as client:
        for _ in range(ANON_MAX_REQUESTS):
            assert (await client.get("/health")).status_code == 200
        refused = await client.get("/health")
        assert refused.status_code == 429
        assert refused.json()["code"] == "anonymous_throttled"
        # The refusal is total: /ready on the same bucket refuses too.
        assert (await client.get("/ready")).status_code == 429


async def test_validation_422_consumes_exactly_one_anonymous_unit():
    """Single-count law: a 422 from a MATCHED route consumes ONE anonymous
    unit at the request stage (no response-stage double count) -- from a
    MAX-1 baseline, the next request refuses. Rejected requests are work."""
    process_state_reset()
    async with _app_client() as client:
        for _ in range(ANON_MAX_REQUESTS):
            resp = await client.post("/v1/crawl", json={})
            assert resp.status_code == 422, resp.status_code
        refused = await client.post("/v1/crawl", json={})
        assert refused.status_code == 429, "422 consumed MAX units; the next refuses"


async def test_405_on_a_caller_metered_route_is_anonymously_metered():
    """HIGH-1. The law: every request consumes one anonymous unit at the REQUEST stage -- a 405, caller's key
    or not, burns the anonymous IP bucket.
    """
    process_state_reset()
    async with _app_client() as client:
        for _ in range(ANON_MAX_REQUESTS):
            resp = await client.options("/v1/crawl")
            assert resp.status_code == 405, resp.status_code
        refused = await client.options("/v1/crawl")
        assert refused.status_code == 429, "405 enumeration oracle must meter"
        assert refused.json()["code"] == "anonymous_throttled"


async def test_oversized_body_413_consumes_exactly_one_anonymous_unit():
    """HIGH-2: middleware ordering made the throttle INNERMOST, so 413/403 short-circuited before it saw the
    request -- the docstring claimed rejected requests consume budget and the code disagreed. Fix: the
    throttle is now OUTERMOST; one 413 burns one unit.
    """
    process_state_reset()
    async with _app_client() as client:
        await _fill_baseline(client)
        oversized = await client.post(
            "/v1/crawl", content=b"x" * 17 * 1024 * 1024, headers={"content-type": "application/json"}
        )
        assert oversized.status_code == 413, oversized.status_code
        await _assert_next_unit_refuses(client)


async def test_origin_rejected_403_consumes_exactly_one_anonymous_unit():
    """HIGH-2, origin arm: a hostile-Origin request is rejected 403 and still
    burns exactly one anonymous unit from the MAX-1 baseline."""
    process_state_reset()
    async with _app_client() as client:
        await _fill_baseline(client)
        rejected = await client.get("/v1/capabilities", headers={"origin": "http://evil.example"})
        assert rejected.status_code == 403, rejected.status_code
        await _assert_next_unit_refuses(client)


async def test_credentialed_mcp_burns_anonymous_ip_bucket():
    """#929: a presented credential no longer skips the anonymous bucket on
    header presence alone (MAX+1 refuses)."""
    process_state_reset()
    request = _built_request("/mcp", {"x-api-key": "any-key"})

    async def call_next(_request: Request) -> Response:
        return Response(status_code=200)

    for _ in range(ANON_MAX_REQUESTS):
        assert (await throttle_anonymous_surfaces(request, call_next)).status_code == 200
    refused = await throttle_anonymous_surfaces(request, call_next)
    assert refused.status_code == 429


@pytest.mark.parametrize(
    "path",
    ["/docs", "/redoc", "/docs/oauth2-redirect"],
)
async def test_every_docs_surface_is_metered(path):
    """Each static docs surface answers within budget and refuses past it."""
    process_state_reset()
    async with _app_client() as client:
        first = await client.get(path)
        assert first.status_code == 200
        for _ in range(ANON_MAX_REQUESTS):
            await client.get(path)
        assert (await client.get(path)).status_code == 429


async def _spend_metrics_budget(client) -> None:
    for _ in range(ANON_MAX_REQUESTS):
        assert (await client.get("/metrics")).status_code == 200


async def test_operator_token_metrics_never_ip_throttled():
    """#914 row 1: operator-token /metrics scrape is the operator's own caller."""
    process_state_reset()
    async with _admin_app_client() as (client, _):
        await _spend_metrics_budget(client)
        assert (await client.get("/metrics", headers={"x-api-key": "test-admin-token"})).status_code == 200


async def test_anonymous_metrics_never_meters_under_the_posture_map():
    """#915 step 3 (supersedes #914 row 2): /metrics is an OPERATOR_SOFT route on
    the derived map, so an anonymous scrape consumes no anonymous IP unit --
    the bucket stays empty and the scrape answers 200 past the old budget."""
    process_state_reset()
    async with _admin_app_client() as (client, _):
        await _spend_metrics_budget(client)
        assert (await client.get("/metrics")).status_code == 200
        assert shared_throttle().residence() == 0


async def test_operator_token_health_still_meters():
    """#914 row 3: the operator-token skip is scoped to /metrics only; /health is
    anonymous-metered (in ANONYMOUS_METERED), so an operator token does not free it."""
    process_state_reset()
    async with _admin_app_client() as (client, _):
        for _ in range(ANON_MAX_REQUESTS):
            resp = await client.get("/health", headers={"x-api-key": "test-admin-token"})
            assert resp.status_code == 200, resp.status_code
        refused = await client.get("/health", headers={"x-api-key": "test-admin-token"})
        assert refused.status_code == 429, refused.text
        assert refused.json()["code"] == "anonymous_throttled"


async def test_operator_token_on_a_caller_route_still_burns_ip_bucket():
    """#914 row 4 / #986: the OPERATOR token is not a caller key, so it buys no
    exemption -- a non-/metrics request carrying it still consumes an anonymous unit."""
    process_state_reset()
    await _call_through("/v1/crawl", {"x-api-key": "test-admin-token"})
    assert shared_throttle().residence() == 1


async def test_valid_key_does_not_burn_anonymous_ip_bucket():
    """#986: a verified key creates no anonymous bucket on any remote.

    The singleton's absolute residence is never the oracle -- another owner can
    hold a bucket -- so this reads the delta. Mutant: no ``_verified`` skip (3).
    """
    process_state_reset()
    throttle = shared_throttle()
    before = throttle.residence()

    async def proven(_key: str) -> bool:
        return True

    async def call_next(_request: Request) -> Response:
        return Response(status_code=200)

    for index in range(3):
        request = _built_request("/v1/jobs", {"x-api-key": "test-key"}, remote=f"10.0.0.{index + 1}")
        request.scope["app"] = SimpleNamespace(
            state=SimpleNamespace(caller_key_store=SimpleNamespace(akey_body_proven=proven))
        )
        assert (await throttle_anonymous_surfaces(request, call_next)).status_code == 200
    burned = throttle.residence() - before
    assert burned == 0, f"a verified key burned {burned} anonymous buckets"


def _built_request(path: str, headers: dict[str, str], remote: str = "10.0.0.9") -> Request:
    """A constructed ASGI HTTP request scope with a fixed remote client."""
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST" if path != "/metrics" else "GET",
        "path": path,
        "raw_path": path.encode(),
        "headers": httpx.Headers(headers).raw,
        "client": (remote, 1234),
        "server": ("test", 80),
        "scheme": "http",
        "query_string": b"",
        "root_path": "",
    }
    return Request(scope)


async def _call_through(path: str, headers: dict[str, str]) -> None:
    """Drive the anonymous middleware with a built request and a pass-through tail."""
    request = _built_request(path, headers)

    async def call_next(_request: Request) -> Response:
        return Response(status_code=200)

    assert (await throttle_anonymous_surfaces(request, call_next)).status_code == 200


async def test_garbage_key_still_burns_anonymous_ip_bucket():
    """#986: a garbage key MUST still burn the anonymous IP bucket.

    A garbage key does not parse as a live key, so the anonymous meter
    runs normally and refuses at the boundary.
    """
    process_state_reset()
    request = _built_request("/v1/jobs", {"x-api-key": "garbage-key"})
    # An unwired app would make _verified short-circuit to False, hiding the mutant
    # where a stored caller is waved through; the store must actually be consulted.
    request.scope["app"] = SimpleNamespace(state=SimpleNamespace(caller_key_store=_UnprovenStore()))

    async def call_next(_request: Request) -> Response:
        return Response(status_code=200)

    for _ in range(ANON_MAX_REQUESTS):
        result = await throttle_anonymous_surfaces(request, call_next)
        assert result.status_code == 200
    refused = await throttle_anonymous_surfaces(request, call_next)
    assert refused.status_code == 429


class _UnprovenStore:
    """A caller-key store that proves no presented body: the invalid-key path."""

    async def akey_body_proven(self, key: str) -> bool:
        return False


async def test_posture_map_gates_the_anonymous_meter():
    """#915 step 3: the meter consults app.state.route_postures; an OPERATOR or
    OPERATOR_SOFT route never consumes an anonymous IP unit, whatever the
    middleware's prefix tables say."""
    from fastapi import FastAPI

    from crawlutron_rest.api.route_policy import RoutePolicy

    app = FastAPI()
    app.state.route_postures = {("get", "/stub"): RoutePolicy.OPERATOR}

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/stub",
        "headers": [(b"host", b"test"), (b"x-forwarded-for", b"203.0.113.9")],
        "query_string": b"",
        "app": app,
    }
    request = Request(scope)
    consumed: list[str] = []

    async def call_next(req: Request) -> Response:
        consumed.append(req.url.path)
        return Response(status_code=200)

    from crawlutron_rest.api import anonymous_meter_middleware as mw

    metered: list[str] = []

    async def spy(peer: str | None) -> None:
        metered.append(str(peer))

    class _StubThrottle(Throttle):
        async def acheck_anon(self, remote: str | None) -> None:
            await spy(remote)

    await mw.throttle_anonymous_surfaces(request, call_next, meter=_StubThrottle())
    assert consumed == ["/stub"]  # the request proceeds
    assert metered == []  # but the meter is never consulted on an OPERATOR route
