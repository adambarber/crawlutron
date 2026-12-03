"""Coverage pins for the SDK client's retry and error branches."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from crawlutron_sdk import CrawlutronClient, CrawlutronClientSync
from crawlutron_sdk._deadline import Timing
from crawlutron_sdk.errors import (
    CrawlutronTooManyRequestsError,
    CrawlutronTransportError,
)
from crawlutron_sdk.models import (
    AdmitRequest,
    AgentHintsResponse,
    CapabilitiesResponse,
    CrawlAccepted,
    CrawlRequest,
    HealthResponse,
    JobCreateRequest,
    JobStatusResponse,
    ReadinessResponse,
    SearchRequest,
    SearchResponse,
    WatchCreateRequest,
    WatchListResponse,
    WatchState,
)
from tests._clocks import Timeline

_ERROR_BODY = {"code": "busy", "message": "busy", "details": {}}
_READY = {
    "status": "ready",
    "active_requests": 0,
    "max_active_requests": 8,
    "saturated": False,
}
_JOB_STATUS = {
    "job_id": "j1",
    "status": "running",
    "root_url": "https://example.com/",
    "kind": "resumable",
    "created_at": 1.0,
    "updated_at": 1.0,
    "frontier_size": 1,
    "visited_size": 1,
    "results_count": 1,
}
_WATCH_STATE = {
    "watch_id": "w1",
    "owner": "u",
    "url": "https://example.com/",
    "interval_seconds": 60,
    "status": "active",
    "next_check_at": 1.0,
    "last_checked_at": None,
    "created_at": 1.0,
    "updated_at": 1.0,
}
_SEARCH_BODY = {
    "success": True,
    "query": "hello",
    "provider": "x",
    "limit": 2,
    "data": [],
}


def _client(handler, *, timing=None) -> CrawlutronClient:
    return CrawlutronClient(transport=httpx.MockTransport(handler), base_url="http://test", timing=timing)


def _timed_client(handler):
    """Client whose sleeps advance an owned Timeline; returns (client, timeline, delays)."""
    timeline = Timeline()
    delays: list[float] = []

    async def fake_async_sleep(delay: float) -> None:
        if delay:
            delays.append(delay)
            timeline.now += delay
        await asyncio.sleep(0)

    timing = Timing(clock=timeline, async_sleep=fake_async_sleep)
    return (
        CrawlutronClient(
            transport=httpx.MockTransport(handler),
            base_url="http://test",
            timing=timing,
        ),
        timeline,
        delays,
    )


def _scripted(statuses, seen, ok_body):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        index = min(len(seen) - 1, len(statuses) - 1)
        status = statuses[index]
        if status == 200:
            return httpx.Response(200, json=ok_body)
        return httpx.Response(status, json=_ERROR_BODY, headers={"Retry-After": "2"})

    return handler


@pytest.mark.asyncio
async def test_async_get_retries_429_and_records_delay():
    """A read answered 429 is re-sent once and the Retry-After delay is requested."""
    seen: list[httpx.Request] = []
    client, timeline, delays = _timed_client(_scripted([429, 200], seen, _READY))
    try:
        ready = await client.ready()
    finally:
        await client.aclose()
    assert isinstance(ready, ReadinessResponse)
    assert [request.method for request in seen] == ["GET", "GET"]
    assert delays == [2.0]


@pytest.mark.asyncio
async def test_async_retry_bounded_at_max_retries():
    """An unrecovered read gives up after a finite number of re-sends."""
    seen: list[httpx.Request] = []
    client, _, _ = _timed_client(_scripted([429] * 10, seen, _READY))
    try:
        with pytest.raises(CrawlutronTooManyRequestsError):
            await client.ready()
    finally:
        await client.aclose()
    assert len(seen) == 4


@pytest.mark.asyncio
async def test_async_post_429_sent_once():
    """A rate-limited job creation is never re-sent: it may already have landed."""
    seen: list[httpx.Request] = []
    client = _client(_scripted([429], seen, {}))
    try:
        with pytest.raises(CrawlutronTooManyRequestsError):
            await client.create_job(JobCreateRequest(root_url="https://example.com/"))
    finally:
        await client.aclose()
    assert [request.method for request in seen] == ["POST"]
    assert seen[0].url.path == "/v1/jobs"


@pytest.mark.asyncio
async def test_async_poll_timeout_message():
    """A wait_for whose budget expires raises a timeout naming the request and bound."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            202,
            json={"status": "accepted", "request_id": "abc", "status_url": "/v1/crawl/abc"},
        )

    client = _client(handler)
    try:
        with pytest.raises(CrawlutronTransportError) as excinfo:
            await client.wait_for("abc", poll_interval=0, max_wait=0.2)
    finally:
        await client.aclose()
    assert "did not reach a terminal state within 0.2s" in str(excinfo.value)


@pytest.mark.asyncio
async def test_async_poll_transport_error_raises_with_budget_left():
    """A transport error mid-poll is re-raised while the budget is not exhausted."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    client = _client(handler)
    try:
        with pytest.raises(CrawlutronTransportError, match="boom"):
            await client.wait_for("abc", poll_interval=0, max_wait=60)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_async_sync_only_transport_refused():
    """An async client refuses a sync-only transport with a named error."""

    class _SyncOnly(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={})

    client = CrawlutronClient(transport=_SyncOnly(), base_url="http://test")
    try:
        with pytest.raises(CrawlutronTransportError, match="sync-only transport"):
            await client.ready()
    finally:
        await client.aclose()


_ASYNC_CASES = [
    ("GET", "/v1/jobs/j1", JobStatusResponse, _JOB_STATUS),
    ("POST", "/v1/jobs/j1/control", JobStatusResponse, _JOB_STATUS),
    ("DELETE", "/v1/jobs/j1", None, {}),
    ("POST", "/v1/search", SearchResponse, _SEARCH_BODY),
    ("POST", "/v1/watches", WatchState, _WATCH_STATE),
    ("GET", "/v1/watches", WatchListResponse, {"watches": [], "total": 0}),
    ("GET", "/v1/watches/w1", WatchState, _WATCH_STATE),
    ("DELETE", "/v1/watches/w1", None, {}),
    (
        "GET",
        "/v1/capabilities",
        CapabilitiesResponse,
        {
            "service": "crawlutron",
            "version": "1",
            "policy_schema_version": "1",
            "supported_strategies": [],
            "supported_extractions": [],
            "supported_classifications": [],
            "output_fields": [],
            "default_limits": {},
            "features": {},
            "auth": {},
            "crawl_timing": {},
            "search": {},
            "mcp": {},
            "openapi_url": "/openapi.json",
            "swagger_ui_url": "/docs",
        },
    ),
    (
        "GET",
        "/v1/agent-hints",
        AgentHintsResponse,
        {
            "service": "crawlutron",
            "strategies": {},
            "extractions": {},
            "guidance": [],
            "example_policies": {},
        },
    ),
    ("GET", "/health", HealthResponse, {"status": "healthy"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,model,body", _ASYNC_CASES)
async def test_async_methods_return_typed_responses(method, path, model, body):
    """Every async door returns the expected response type for a 200."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == method
        assert request.url.path == path
        return httpx.Response(200, json=body)

    client = _client(handler)
    try:
        response: object
        if method == "GET" and path == "/v1/jobs/j1":
            response = await client.get_job("j1")
        elif method == "POST" and path == "/v1/jobs/j1/control":
            response = await client.control_job("j1", "pause")
        elif method == "DELETE" and path == "/v1/jobs/j1":
            await client.delete_job("j1")
            return
        elif method == "POST" and path == "/v1/search":
            response = await client.search(SearchRequest(query="hello"))
        elif method == "POST" and path == "/v1/watches":
            response = await client.create_watch(
                WatchCreateRequest(url="https://example.com/", interval_seconds=60)
            )
        elif method == "GET" and path == "/v1/watches":
            response = await client.list_watches()
        elif method == "GET" and path == "/v1/watches/w1":
            response = await client.get_watch("w1")
        elif method == "DELETE" and path == "/v1/watches/w1":
            await client.delete_watch("w1")
            return
        elif method == "GET" and path == "/v1/capabilities":
            response = await client.capabilities()
        elif method == "GET" and path == "/v1/agent-hints":
            response = await client.agent_hints()
        elif method == "GET" and path == "/health":
            response = await client.health()
        else:  # pragma: no cover - guard only
            raise AssertionError(f"unhandled {method} {path}")
    finally:
        await client.aclose()
    if model is not None:
        assert isinstance(response, model)


def _sync_client(handler, *, timing=None) -> CrawlutronClientSync:
    return CrawlutronClientSync(transport=httpx.MockTransport(handler), base_url="http://test", timing=timing)


def test_sync_async_only_transport_refused():
    """A sync client refuses an async-only transport with a named error."""

    class _AsyncOnly(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={})

    client = CrawlutronClientSync(transport=_AsyncOnly(), base_url="http://test")
    try:
        with pytest.raises(CrawlutronTransportError, match="async-only transport"):
            client.ready()
    finally:
        client.close()


def test_sync_transport_failure_raises():
    """A sync transport failure becomes a CrawlutronTransportError."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    client = _sync_client(handler)
    try:
        with pytest.raises(CrawlutronTransportError, match="boom"):
            client.ready()
    finally:
        client.close()


def test_sync_crawl_async_returns_accepted():
    """The sync crawl_async door returns the accepted handle."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            202,
            json={"status": "accepted", "request_id": "abc", "status_url": "/v1/crawl/abc"},
        )

    client = _sync_client(handler)
    try:
        accepted = client.crawl_async(CrawlRequest(url="https://example.com/"))
    finally:
        client.close()
    assert isinstance(accepted, CrawlAccepted)
    assert accepted.request_id == "abc"


def test_sync_wait_for_polls_then_succeeds():
    """Sync wait_for polls 202 answers until a terminal result arrives."""
    states = iter([202, 202, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        status = next(states)
        if status == 200:
            return httpx.Response(
                200,
                json={
                    "request_id": "abc",
                    "submitted_count": 1,
                    "policy_schema_version": "1",
                    "success": True,
                    "results": [],
                },
            )
        return httpx.Response(
            202,
            json={"status": "accepted", "request_id": "abc", "status_url": "/v1/crawl/abc"},
        )

    client = _sync_client(handler)
    try:
        response = client.wait_for("abc", poll_interval=0, max_wait=5)
    finally:
        client.close()
    assert response.request_id == "abc"


def test_sync_health_returns_response():
    """Sync health returns a typed HealthResponse."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "healthy"})

    client = _sync_client(handler)
    try:
        response = client.health()
    finally:
        client.close()
    assert isinstance(response, HealthResponse)
    assert response.status == "healthy"


@pytest.mark.asyncio
async def test_async_wait_for_no_budget_polls_once():
    """wait_for with max_wait=None polls once with no remaining bound (remaining is None)."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "request_id": "abc",
                "submitted_count": 1,
                "policy_schema_version": "1",
                "success": True,
                "results": [],
            },
        )

    async with _client(handler) as client:
        response = await client.wait_for("abc", max_wait=None)
    assert response.request_id == "abc"


def test_sync_wait_for_transport_error_raises():
    """A sync transport error mid-poll is re-raised while budget remains."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    client = _sync_client(handler)
    try:
        with pytest.raises(CrawlutronTransportError, match="boom"):
            client.wait_for("abc", poll_interval=0, max_wait=60)
    finally:
        client.close()


def test_sync_wait_for_timeout():
    """Sync wait_for whose budget expires raises the timeout error."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            202,
            json={"status": "accepted", "request_id": "abc", "status_url": "/v1/crawl/abc"},
        )

    client = _sync_client(handler)
    try:
        with pytest.raises(CrawlutronTransportError) as excinfo:
            client.wait_for("abc", poll_interval=0, max_wait=0.2)
    finally:
        client.close()
    assert "did not reach a terminal state within 0.2s" in str(excinfo.value)


def test_sync_admit_returns_response():
    """Sync admit returns a typed AdmitResponse."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"admitted": True, "checks": {}})

    client = _sync_client(handler)
    try:
        verdict = client.admit(AdmitRequest(url="https://example.com/"))
    finally:
        client.close()
    assert verdict.admitted is True


def test_sync_capabilities_returns_response():
    """Sync capabilities returns a typed CapabilitiesResponse."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "service": "crawlutron",
                "version": "1",
                "policy_schema_version": "1",
                "supported_strategies": [],
                "supported_extractions": [],
                "supported_classifications": [],
                "output_fields": [],
                "default_limits": {},
                "features": {},
                "auth": {},
                "crawl_timing": {},
                "search": {},
                "mcp": {},
                "openapi_url": "/openapi.json",
                "swagger_ui_url": "/docs",
            },
        )

    client = _sync_client(handler)
    try:
        response = client.capabilities()
    finally:
        client.close()
    assert response.service == "crawlutron"
