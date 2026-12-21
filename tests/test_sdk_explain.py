"""SDK explain/explain_run mirrors, error mapping, and public-method roster."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from crawlutron_sdk import (
    CrawlutronAcceptedError,
    CrawlutronClient,
    CrawlutronClientSync,
    CrawlutronNotFoundError,
)
from tests._sdk_call_matrix import (
    ASYNC_CALLS,
    SYNC_CALLS,
    public_methods,
    run_async_case,
    run_sync_case,
)
from tests._sdk_call_matrix import EXPLAIN_BODY as _EXPLAIN_BODY
from tests._sdk_call_matrix import RUN_BODY as _RUN_BODY

_PENDING_BODY = {
    "code": "pending",
    "message": "Job crawl_running is still pending",
    "details": {"status": "pending"},
}
_NOT_FOUND_BODY = {
    "code": "not_found",
    "message": "crawl_missing was not found",
    "details": {},
}


def _async_client(handler) -> CrawlutronClient:
    return CrawlutronClient(transport=httpx.MockTransport(handler), base_url="http://test")


def _sync_client(handler) -> CrawlutronClientSync:
    return CrawlutronClientSync(transport=httpx.MockTransport(handler), base_url="http://test")


def _get_handler(
    *,
    params: dict[str, str],
    body: dict[str, object],
    path: str | None = None,
    raw_path: bytes | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        if path is not None:
            assert request.url.path == path
        if raw_path is not None:
            assert request.url.raw_path == raw_path
        assert dict(request.url.params) == params
        return httpx.Response(200, json=body)

    return handler


def _run_handler() -> Callable[[httpx.Request], httpx.Response]:
    return _get_handler(
        raw_path=b"/v1/explain/a%2Fb?limit=2&offset=1",
        params={"limit": "2", "offset": "1"},
        body=_RUN_BODY,
    )


def test_sync_explain_sends_query_knobs():
    """Kills dropping url/check_robots/scope/max_pages/occupied_pages from the SDK query."""
    handler = _get_handler(
        path="/v1/explain",
        params={
            "url": "https://example.com/a",
            "check_robots": "true",
            "scope": "https://example.com/",
            "max_pages": "5",
            "occupied_pages": "2",
        },
        body=_EXPLAIN_BODY,
    )
    client = _sync_client(handler)
    try:
        response = client.explain(
            "https://example.com/a",
            True,
            scope="https://example.com/",
            max_pages=5,
            occupied_pages=2,
        )
    finally:
        client.close()
    assert response.would_fetch is True
    assert response.canonical_url == "https://example.com/a"


@pytest.mark.asyncio
async def test_async_explain_emits_url_and_opt_in_and_parses_response():
    """Kills uncovered async explain or default-knob leakage into the query string."""
    handler = _get_handler(
        path="/v1/explain",
        params={"url": "https://example.com/a", "check_robots": "false"},
        body=_EXPLAIN_BODY,
    )
    client = _async_client(handler)
    try:
        response = await client.explain("https://example.com/a")
        sync_client = client.sync()
        assert type(sync_client) is CrawlutronClientSync
        assert sync_client.explain("https://example.com/a") == response
    finally:
        await client.aclose()
        sync_client.close()
    assert response.url == "https://example.com/a"
    assert response.would_fetch is True


def test_sync_explain_run_quotes_request_id_and_pages():
    """Kills unquoted request ids and dropped limit/offset on the sync run door."""
    client = _sync_client(_run_handler())
    try:
        response = client.explain_run("a/b", limit=2, offset=1)
    finally:
        client.close()
    assert response.request_id == "a/b"
    assert response.total_pages == 2
    assert response.offset == 1
    assert response.limit == 2


@pytest.mark.asyncio
async def test_async_explain_run_quotes_request_id_and_pages():
    """Kills unquoted request ids and dropped limit/offset on the async run door."""
    client = _async_client(_run_handler())
    try:
        response = await client.explain_run("a/b", limit=2, offset=1)
    finally:
        await client.aclose()
    assert response.request_id == "a/b"
    assert response.next_offset is None


@pytest.mark.parametrize(
    ("status", "body", "error_type", "code", "message", "details", "expected_status"),
    [
        (
            202,
            _PENDING_BODY,
            CrawlutronAcceptedError,
            "pending",
            "Job crawl_running is still pending",
            {"status": "pending"},
            202,
        ),
        (
            404,
            _NOT_FOUND_BODY,
            CrawlutronNotFoundError,
            "not_found",
            "crawl_missing was not found",
            {},
            404,
        ),
    ],
)
@pytest.mark.parametrize("mode", ["async", "sync"])
async def test_explain_run_maps_202_and_404_to_exact_typed_errors(
    status, body, error_type, code, message, details, expected_status, mode
):
    """Kills explain_run returning invalid_response on 202 instead of typed errors."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/explain/crawl_running"
        return httpx.Response(status, json=body)

    if mode == "async":
        client = _async_client(handler)
        try:
            with pytest.raises(error_type) as caught:
                await client.explain_run("crawl_running")
        finally:
            await client.aclose()
    else:
        sync_client = _sync_client(handler)
        try:
            with pytest.raises(error_type) as caught:
                sync_client.explain_run("crawl_running")
        finally:
            sync_client.close()
    error = caught.value
    assert type(error) is error_type
    assert error.code == code
    assert error.message == message
    assert error.details == details
    assert error.status_code == expected_status


@pytest.mark.parametrize(
    ("method", "kwargs"),
    [
        ("explain", {"max_pages": True}),
        ("explain", {"max_pages": False}),
        ("explain", {"occupied_pages": True}),
        ("explain", {"occupied_pages": False}),
        ("explain_run", {"limit": True}),
        ("explain_run", {"limit": False}),
        ("explain_run", {"offset": True}),
        ("explain_run", {"offset": False}),
    ],
)
@pytest.mark.parametrize("mode", ["sync", "async"])
async def test_explain_boolean_numeric_knobs_refuse_before_the_wire(mode, method, kwargs):
    """Kills forwarding a bool as a page or offset number from either SDK facade."""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_EXPLAIN_BODY if method == "explain" else _RUN_BODY)

    if mode == "async":
        client = _async_client(handler)
        try:
            with pytest.raises(ValueError) as caught:
                if method == "explain":
                    await client.explain("https://example.com/a", **kwargs)
                else:
                    await client.explain_run("crawl_running", **kwargs)
        finally:
            await client.aclose()
    else:
        sync_client = _sync_client(handler)
        try:
            with pytest.raises(ValueError) as caught:
                if method == "explain":
                    sync_client.explain("https://example.com/a", **kwargs)
                else:
                    sync_client.explain_run("crawl_running", **kwargs)
        finally:
            sync_client.close()
    assert str(caught.value) == "a boolean is not a number"
    assert calls == []


@pytest.mark.asyncio
async def test_async_public_sdk_methods_match_declared_call_matrix():
    """Kills a public method escaping the declared call matrix or drifting on the wire."""
    public = public_methods(CrawlutronClient)
    assert {"explain", "explain_run", "health"} <= public, "public roster derivation went blind"
    assert set(ASYNC_CALLS) == public
    for method in sorted(public):
        await run_async_case(method, ASYNC_CALLS[method])


def test_sync_public_sdk_methods_match_declared_call_matrix():
    """Kills a sync public method escaping the declared call matrix or drifting on the wire."""
    public = public_methods(CrawlutronClientSync)
    assert {"explain", "explain_run", "health"} <= public, "public roster derivation went blind"
    assert set(SYNC_CALLS) == public
    for method in sorted(public):
        run_sync_case(method, SYNC_CALLS[method])
