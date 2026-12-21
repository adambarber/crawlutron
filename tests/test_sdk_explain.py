"""SDK explain/explain_run mirrors, error mapping, and public-method roster."""

from __future__ import annotations

import ast
from collections.abc import Callable

import httpx
import pytest

from crawlutron_sdk import (
    CrawlutronAcceptedError,
    CrawlutronClient,
    CrawlutronClientSync,
    CrawlutronNotFoundError,
)

_EXPLAIN_BODY = {
    "url": "https://example.com/a",
    "canonical_url": "https://example.com/a",
    "would_fetch": True,
    "refusal": None,
    "checks": [],
    "strategy_forecast": {},
}
_RUN_BODY = {
    "request_id": "a/b",
    "total_pages": 2,
    "offset": 1,
    "limit": 2,
    "next_offset": None,
    "pages": [],
    "caps": {"recorded": False},
}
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
    finally:
        await client.aclose()
        sync_client.close()
    assert response.url == "https://example.com/a"
    assert response.would_fetch is True
    assert sync_client is not None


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


_CALLED_ATTRIBUTES_CACHE: frozenset[str] | None = None


def _public_sdk_methods() -> dict[str, frozenset[str]]:
    return {
        cls.__name__: frozenset(name for name in dir(cls) if not name.startswith("_"))
        for cls in (CrawlutronClient, CrawlutronClientSync)
    }


def _test_attribute_calls() -> frozenset[str]:
    """Attributes called on client receivers; avoids counting unrelated object.attr calls."""
    global _CALLED_ATTRIBUTES_CACHE
    if _CALLED_ATTRIBUTES_CACHE is not None:
        return _CALLED_ATTRIBUTES_CACHE
    from tests._walk_primitives import discovered_files
    from tests.chokepoint_paths import TESTS_DIR
    from tests.chokepoint_walks import canonical_tree, nodes_of

    names: set[str] = set()
    for path in discovered_files(TESTS_DIR, "*.py"):
        for node in nodes_of(canonical_tree(path)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                receiver = node.func.value
                receiver_id = receiver.id if isinstance(receiver, ast.Name) else None
                if receiver_id in {"client", "sync_client", "sync_handle"}:
                    names.add(node.func.attr)
    _CALLED_ATTRIBUTES_CACHE = frozenset(names)
    return _CALLED_ATTRIBUTES_CACHE


def test_every_public_sdk_method_is_exercised_by_tests():
    """Derives the client method roster from public surface so new methods cannot escape."""
    roster = {name: methods for name, methods in _public_sdk_methods().items()}
    assert all(methods for methods in roster.values()), "the public roster derivation went blind"
    called = _test_attribute_calls()
    missing = {name: sorted(methods - called) for name, methods in roster.items() if methods - called}
    assert not missing, f"public SDK methods never called by tests: {missing}"
