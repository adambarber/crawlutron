"""Shared request/response bodies, client factories and deadline assertions for the SDK client tests."""

from __future__ import annotations

import httpx
import pytest

from crawlutron_sdk import CrawlutronClient, CrawlutronClientSync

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
