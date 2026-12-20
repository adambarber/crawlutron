"""Shared request/response bodies, client factories and deadline assertions for the SDK client tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx
import pytest

from crawlutron_sdk import CrawlutronClient, CrawlutronClientSync
from crawlutron_sdk._deadline import Timing
from crawlutron_sdk.errors import CrawlutronTransportError
from tests._clocks import advance_clock, arrange_clock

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


def watch_state(watch_id: str = "w1") -> dict[str, object]:
    return {
        "watch_id": watch_id,
        "owner": "u",
        "url": "https://example.com/",
        "interval_seconds": 60,
        "status": "active",
        "next_check_at": 1.0,
        "last_checked_at": None,
        "created_at": 1.0,
        "updated_at": 1.0,
    }


_WATCH_STATE = watch_state()

_SEARCH_BODY = {
    "success": True,
    "query": "hello",
    "provider": "x",
    "limit": 2,
    "data": [],
}

_ACCEPTED_BODY = {"status": "accepted", "request_id": "abc", "status_url": "/v1/crawl/abc"}
_HOSTILE_REQUEST_IDS = (
    ("a/b?c#d", b"/v1/crawl/a%2Fb%3Fc%23d"),
    ("é x", b"/v1/crawl/%C3%A9%20x"),
    ("a%2Fb", b"/v1/crawl/a%252Fb"),
    ("..\\..", b"/v1/crawl/..%5C.."),
)
_TERMINAL_BODY = {
    "request_id": "abc",
    "submitted_count": 1,
    "policy_schema_version": "1",
    "success": True,
    "results": [],
}
_CAPABILITIES_BODY = {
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
}


def _accepted_handler(request: httpx.Request) -> httpx.Response:
    del request
    return httpx.Response(202, json=_ACCEPTED_BODY)


def _boom_handler(request: httpx.Request):
    del request
    raise httpx.ConnectError("boom")


def _terminal_handler(request: httpx.Request) -> httpx.Response:
    del request
    return httpx.Response(200, json=_TERMINAL_BODY)


def _health_handler(request: httpx.Request) -> httpx.Response:
    del request
    return httpx.Response(200, json={"status": "healthy"})


def _scripted(statuses, seen, ok_body):
    """Replay ``statuses`` per request, returning ``ok_body`` on 200."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        index = min(len(seen) - 1, len(statuses) - 1)
        status = statuses[index]
        if status == 200:
            return httpx.Response(200, json=ok_body)
        return httpx.Response(status, json=_ERROR_BODY, headers={"Retry-After": "2"})

    return handler


def _client(handler, *, timing=None) -> CrawlutronClient:
    return CrawlutronClient(transport=httpx.MockTransport(handler), base_url="http://test", timing=timing)


def _sync_client(handler, *, timing=None) -> CrawlutronClientSync:
    return CrawlutronClientSync(transport=httpx.MockTransport(handler), base_url="http://test", timing=timing)


def _assert_two_poll_attempts(harness) -> None:
    assert harness.requested_timeouts == [pytest.approx(0.2), pytest.approx(0.1)]
    assert harness.requested_sleeps == [0.0, 0.0]


def _path_recording_handler(seen: list[bytes]):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        seen.append(request.url.raw_path)
        return httpx.Response(200, json=_TERMINAL_BODY)

    return handler


def _path_checked_result_handler(inner):
    def handler(request: httpx.Request) -> httpx.Response:
        assert (request.method, request.url.path) == ("GET", "/v1/crawl/abc")
        return inner(request)

    return handler


def _crawl_and_wait_handler(harness, states):
    """Pin the crawl POST door and every poll GET path along the scripted states."""
    sequence = harness.sequence_handler(states)
    expected = iter([("POST", "/v1/crawl")] + [("GET", "/v1/crawl/abc")] * (len(states) - 1))

    def handler(request: httpx.Request) -> httpx.Response:
        assert next(expected) == (request.method, request.url.path)
        return sequence(request)

    return handler


def capturing_handler(
    payload: dict[str, object],
) -> tuple[list[httpx.Request], Callable[[httpx.Request], httpx.Response]]:
    """A handler recording every request and answering ``payload`` as JSON."""
    captured: list[httpx.Request] = []

    def capture_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=payload)

    return captured, capture_handler


class AsyncOnlyTransport(httpx.AsyncBaseTransport):
    """A transport the blocking client must refuse as async-only."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})


def _deadline_crossing_handler():
    state, clock = arrange_clock(0.0)

    def handler(request: httpx.Request) -> httpx.Response:
        advance_clock(state, 10.0)
        raise httpx.ConnectError("boom", request=request)

    return clock, handler


async def assert_async_transport_error_crosses_deadline_is_timeout() -> None:
    """Async: a slow fetch crosses the budget and surfaces as the timeout."""
    clock, handler = _deadline_crossing_handler()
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


def assert_sync_transport_error_crosses_deadline_is_timeout() -> None:
    """Sync: a slow fetch crosses the budget and surfaces as the timeout."""
    clock, handler = _deadline_crossing_handler()
    client = CrawlutronClientSync(
        transport=httpx.MockTransport(handler),
        base_url="http://x",
        timing=Timing(clock=clock, sleep=lambda d: None),
    )
    try:
        with pytest.raises(CrawlutronTransportError) as excinfo:
            client.wait_for("j1", poll_interval=0, max_wait=1.0)
    finally:
        client.close()
    assert "did not reach a terminal state within 1.0s" in str(excinfo.value)
    assert "boom" not in str(excinfo.value)


def assert_sync_refuses_async_only(operation) -> None:
    """Run ``operation`` on a sync client over an async-only transport; it must refuse."""
    client = CrawlutronClientSync(transport=AsyncOnlyTransport(), base_url="http://test")
    try:
        with pytest.raises(CrawlutronTransportError, match="async-only transport"):
            operation(client)
    finally:
        client.close()


def recording_handler(
    seen: list[httpx.Request],
    *,
    body: dict[str, object] | None = None,
    status_code: int = 200,
):
    """An httpx transport handler recording every request and answering JSON."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status_code, json={} if body is None else body)

    return handler
