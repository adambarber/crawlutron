"""Coverage pins for the SDK client's async retry and error branches."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from crawlutron_sdk import CrawlutronClient
from crawlutron_sdk._deadline import Timing
from crawlutron_sdk.errors import (
    CrawlutronTooManyRequestsError,
    CrawlutronTransportError,
)
from crawlutron_sdk.models import (
    AgentHintsResponse,
    CapabilitiesResponse,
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
from tests._sdk_coverage_bodies import (
    _JOB_STATUS,
    _READY,
    _SEARCH_BODY,
    _WATCH_STATE,
    _scripted,
)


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
async def test_async_poll_transport_error_with_exhausted_budget_is_timeout():
    """Exhausted-budget transport error surfaces as the timeout, not the transport error."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    client = _client(handler)
    try:
        with pytest.raises(CrawlutronTransportError) as excinfo:
            await client.wait_for("j1", poll_interval=0.0, max_wait=0.0)
    finally:
        await client.aclose()
    assert "did not reach a terminal state within 0.0s" in str(excinfo.value)
    assert "boom" not in str(excinfo.value)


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


@pytest.mark.asyncio
async def test_async_poll_transport_error_crosses_deadline_is_timeout():
    """A slow fetch that advances the clock past the deadline surfaces as the timeout, not 'boom'."""

    now = [0.0]

    def clock():
        return now[0]

    def handler(request: httpx.Request) -> httpx.Response:
        now[0] += 10.0  # the fetch crosses the deadline
        raise httpx.ConnectError("boom", request=request)

    client = CrawlutronClient(
        transport=httpx.MockTransport(handler),
        base_url="http://x",
        timing=Timing(clock=clock, async_sleep=lambda d: asyncio.sleep(0)),
    )
    try:
        with pytest.raises(CrawlutronTransportError) as excinfo:
            await client.wait_for("j1", poll_interval=0.0, max_wait=1.0)
    finally:
        await client.aclose()
    assert "did not reach a terminal state within 1.0s" in str(excinfo.value)
    assert "boom" not in str(excinfo.value)
