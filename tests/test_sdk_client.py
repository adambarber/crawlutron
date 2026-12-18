from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

import httpx
import pytest

from crawlutron_sdk import (
    CrawlutronBadRequestError,
    CrawlutronClient,
    CrawlutronClientClosedRequestError,
    CrawlutronClientSync,
    CrawlutronConflictError,
    CrawlutronUnauthorizedError,
)
from crawlutron_sdk.errors import (
    CrawlutronAcceptedError,
    CrawlutronBadGatewayError,
    CrawlutronError,
    CrawlutronForbiddenError,
    CrawlutronInternalServerError,
    CrawlutronNotFoundError,
    CrawlutronServiceUnavailableError,
    CrawlutronTooManyRequestsError,
    CrawlutronTransportError,
    CrawlutronUnprocessableEntityError,
)
from crawlutron_sdk.models import (
    AdmitRequest,
    CrawlRequest,
    CrawlResponse,
    MapRequest,
    PolicySuggestionsResponse,
    RenderRequest,
    SiteMapResponse,
)
from tests._sdk_coverage_bodies import (
    _assert_two_poll_attempts,
    _client,
    _crawl_and_wait_handler,
    _path_checked_result_handler,
    _sync_client,
)
from tests.sdk.deadline_harness import DeadlineHarness

_CRAWL_BODY = {
    "request_id": "abc",
    "submitted_count": 1,
    "policy_schema_version": "1",
    "success": True,
    "results": [],
}


@asynccontextmanager
async def _served(handler, *, timing=None) -> AsyncGenerator[CrawlutronClient]:
    client = _client(handler, timing=timing)
    try:
        yield client
    finally:
        await client.aclose()


@asynccontextmanager
async def _hanging_server() -> AsyncGenerator[str]:
    """Accept a connection and never answer, so only a client timeout ends the wait."""
    writers: list[asyncio.StreamWriter] = []

    async def _hold(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        await reader.read()

    server = await asyncio.start_server(_hold, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        for writer in writers:
            writer.close()
        server.close()
        await server.wait_closed()


@asynccontextmanager
async def _served_sync(handler, *, timing=None) -> AsyncGenerator[CrawlutronClientSync]:
    client = _sync_client(handler, timing=timing)
    try:
        yield client
    finally:
        client.close()


def _assert_three_polls(harness: DeadlineHarness, response: CrawlResponse) -> None:
    assert response.request_id == "abc"
    assert harness.requested_timeouts == [pytest.approx(5.0)] * 3
    assert harness.requested_sleeps == [0.0, 0.0]


def _crawl_200(request: httpx.Request) -> httpx.Response:
    assert request.method == "POST"
    assert request.url.path == "/v1/crawl"
    return httpx.Response(200, json=_CRAWL_BODY)


def _accepted(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        202,
        json={"status": "accepted", "request_id": "abc", "status_url": "/v1/crawl/abc"},
    )


def _url_handler(path: str, body: dict[str, object]) -> Callable[[httpx.Request], httpx.Response]:
    def url_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == path
        assert '"url":"https://example.com/"' in request.read().decode()
        return httpx.Response(200, json=body)

    return url_handler


def _capturing_handler(
    payload: dict[str, object],
) -> tuple[list[httpx.Request], Callable[[httpx.Request], httpx.Response]]:
    captured: list[httpx.Request] = []

    def capture_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=payload)

    return captured, capture_handler


@pytest.mark.asyncio
async def test_crawl_returns_response():
    async with _served(_crawl_200) as client:
        response = await client.crawl(CrawlRequest(url="https://example.com/"))
    assert isinstance(response, CrawlResponse)
    assert response.request_id == "abc"


@pytest.mark.asyncio
async def test_crawl_async_returns_accepted():
    async with _served(_accepted) as client:
        accepted = await client.crawl_async(CrawlRequest(url="https://example.com/"))
    assert accepted.request_id == "abc"
    assert accepted.status_url == "/v1/crawl/abc"


@pytest.mark.asyncio
async def test_get_crawl_result_200():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/crawl/abc"
        return httpx.Response(200, json=_CRAWL_BODY)

    async with _served(handler) as client:
        response = await client.get_crawl_result("abc")
    assert response.request_id == "abc"


@pytest.mark.asyncio
async def test_get_crawl_result_202_raises_accepted():
    async with _served(_accepted) as client:
        with pytest.raises(CrawlutronAcceptedError) as excinfo:
            await client.get_crawl_result("abc")
    assert excinfo.value.status_code == 202


@pytest.mark.asyncio
async def test_get_crawl_result_404_raises_not_found():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"code": "not_found", "message": "gone", "details": {}})

    async with _served(handler) as client:
        with pytest.raises(CrawlutronNotFoundError) as excinfo:
            await client.get_crawl_result("missing")
    assert excinfo.value.status_code == 404


@pytest.mark.asyncio
async def test_wait_for_polls_then_succeeds():
    """Fast polls use the fake clock; kills single-fetch and unclamped-timeout mutants."""
    harness = DeadlineHarness()
    handler = _path_checked_result_handler(harness.sequence_handler([202, 202, 200]))

    async with _served(handler, timing=harness.timing()) as client:
        response = await client.wait_for("abc", poll_interval=0, max_wait=5)
    _assert_three_polls(harness, response)


@pytest.mark.asyncio
async def test_wait_for_timeout_raises_transport_error():
    """Deadline expiry names the bound; kills doubled-deadline, wrong-door and missing-sleep mutants."""
    harness = DeadlineHarness()
    handler = _path_checked_result_handler(harness.poll_handler(cost=0.02))

    async with _served(handler, timing=harness.timing()) as client:
        with pytest.raises(CrawlutronTransportError) as excinfo:
            await client.wait_for("abc", poll_interval=0.06, max_wait=0.15)
    assert str(excinfo.value) == "crawl abc did not reach a terminal state within 0.15s"
    assert harness.requested_timeouts == [pytest.approx(0.15), pytest.approx(0.07)]
    assert harness.requested_sleeps == [pytest.approx(0.06), pytest.approx(0.05)]


@pytest.mark.asyncio
async def test_admit_returns_response():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/admit"
        return httpx.Response(200, json={"admitted": True, "checks": {}})

    async with _served(handler) as client:
        verdict = await client.admit(AdmitRequest(url="https://example.com/"))
    assert verdict.admitted is True


@pytest.mark.asyncio
async def test_api_key_is_sent_as_header():
    captured, handler = _capturing_handler({"admitted": True, "checks": {}})

    client = CrawlutronClient(
        transport=httpx.MockTransport(handler),
        base_url="http://test",
        api_key="secret-key",
    )
    try:
        await client.admit(AdmitRequest(url="https://example.com/"))
    finally:
        await client.aclose()
    assert captured[0].headers.get("X-API-Key") == "secret-key"


@pytest.mark.asyncio
async def test_server_errors_map_to_typed_errors():
    cases = {
        400: CrawlutronBadRequestError,
        409: CrawlutronConflictError,
        499: CrawlutronClientClosedRequestError,
        401: CrawlutronUnauthorizedError,
        403: CrawlutronForbiddenError,
        429: CrawlutronTooManyRequestsError,
        500: CrawlutronInternalServerError,
        502: CrawlutronBadGatewayError,
        503: CrawlutronServiceUnavailableError,
        422: CrawlutronUnprocessableEntityError,
    }
    for status, klass in cases.items():

        def handler(request: httpx.Request, status: int = status) -> httpx.Response:
            return httpx.Response(status, json={"code": "c", "message": "m", "details": {}})

        async with _served(handler) as client:
            with pytest.raises(klass):
                await client.admit(AdmitRequest(url="https://example.com/"))


@pytest.mark.asyncio
async def test_unmapped_status_falls_to_generic_base_error():
    _ = CrawlutronError  # import guard keeps the base in scope for the assert

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(418, json={"code": "teapot", "message": "m", "details": {}})

    async with _served(handler) as client:
        with pytest.raises(CrawlutronError) as excinfo:
            await client.admit(AdmitRequest(url="https://example.com/"))
    assert type(excinfo.value) is CrawlutronError


@pytest.mark.asyncio
async def test_transport_failure_raises_transport_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    async with _served(handler) as client:
        with pytest.raises(CrawlutronTransportError):
            await client.admit(AdmitRequest(url="https://example.com/"))


@pytest.mark.asyncio
async def test_sync_get_crawl_result_202_raises_accepted():
    async with _served_sync(_accepted) as client:
        with pytest.raises(CrawlutronAcceptedError) as excinfo:
            client.get_crawl_result("abc")
    assert excinfo.value.status_code == 202


@pytest.mark.asyncio
async def test_sync_crawl_202_raises_accepted():
    async with _served_sync(_accepted) as client:
        with pytest.raises(CrawlutronAcceptedError) as excinfo:
            client.crawl(CrawlRequest(url="https://example.com/"))
    assert excinfo.value.status_code == 202


@pytest.mark.asyncio
async def test_crawl_202_parity_between_transports():
    async with _served(_accepted) as async_client:
        with pytest.raises(CrawlutronAcceptedError):
            await async_client.crawl(CrawlRequest(url="https://example.com/"))
    async with _served_sync(_accepted) as sync_client:
        with pytest.raises(CrawlutronAcceptedError):
            sync_client.crawl(CrawlRequest(url="https://example.com/"))


@pytest.mark.asyncio
async def test_sync_wait_for_polls_then_succeeds():
    """Sync twin polls on the fake clock; kills single-fetch and unclamped-timeout mutants."""
    harness = DeadlineHarness()
    handler = _path_checked_result_handler(harness.sequence_handler([202, 202, 200]))

    async with _served_sync(handler, timing=harness.timing()) as client:
        response = client.wait_for("abc", poll_interval=0, max_wait=5)
    _assert_three_polls(harness, response)


def test_sync_client_crawl():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_CRAWL_BODY)

    client = _sync_client(handler)
    try:
        response = client.crawl(CrawlRequest(url="https://example.com/"))
    finally:
        client.close()
    assert response.request_id == "abc"


def test_sync_mirrors_the_injected_transport():
    fired: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        fired.append(request.method)
        return httpx.Response(200, json=_CRAWL_BODY)

    async_client = CrawlutronClient(transport=httpx.MockTransport(handler), base_url="http://test")
    sync_handle = async_client.sync()
    try:
        response = sync_handle.crawl(CrawlRequest(url="https://example.com/"))
    finally:
        sync_handle.close()
    assert fired == ["POST"]
    assert response.request_id == "abc"


class _AsyncOnlyTransport(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_CRAWL_BODY)


def test_sync_refuses_an_async_only_transport():
    async_client = CrawlutronClient(transport=_AsyncOnlyTransport(), base_url="http://test")
    sync_handle = async_client.sync()
    try:
        with pytest.raises(CrawlutronTransportError, match="async-only transport"):
            sync_handle.crawl(CrawlRequest(url="https://example.com/"))
    finally:
        sync_handle.close()


def test_sync_client_refuses_an_async_only_transport_directly():
    client = CrawlutronClientSync(transport=_AsyncOnlyTransport(), base_url="http://test")
    try:
        with pytest.raises(CrawlutronTransportError, match="async-only transport"):
            client.crawl(CrawlRequest(url="https://example.com/"))
    finally:
        client.close()


_ASYNC_ONLY_SUBSET = frozenset({"aclose", "crawl_and_wait", "sync"})


def _public_methods(cls: type) -> frozenset[str]:
    return frozenset(name for name in dir(cls) if not name.startswith("_"))


def test_sync_client_mirrors_every_async_public_method():
    async_public = _public_methods(CrawlutronClient)
    sync_public = _public_methods(CrawlutronClientSync)
    missing = async_public - sync_public - _ASYNC_ONLY_SUBSET
    assert not missing, f"sync client missing async-twins: {sorted(missing)}"


def test_sync_client_adds_no_unmirrored_public_method():
    async_public = _public_methods(CrawlutronClient) | _ASYNC_ONLY_SUBSET
    sync_public = _public_methods(CrawlutronClientSync) - {"close"}
    extra = sync_public - async_public
    assert not extra, f"sync client has unmirrored public methods: {sorted(extra)}"


@pytest.mark.asyncio
async def test_crawl_and_wait_returns_response():
    """crawl_and_wait polls on the fake clock; kills ignored-timing and real-clock wait legs."""
    harness = DeadlineHarness()

    async with _served(_crawl_and_wait_handler(harness, [202, 202, 200]), timing=harness.timing()) as client:
        response = await client.crawl_and_wait(CrawlRequest(url="https://example.com/"))
    assert response.request_id == "abc"
    assert harness.requested_timeouts == [pytest.approx(300.0), pytest.approx(60.0), pytest.approx(59.0)]
    assert harness.requested_sleeps == [pytest.approx(1.0)]


@pytest.mark.asyncio
async def test_map_snapshot_posts_frontier_request():
    handler = _url_handler("/v1/map", {"url": "https://example.com/", "links": ["https://example.com/a"]})

    async with _served(handler) as client:
        response = await client.map_snapshot(MapRequest(url="https://example.com/"))
    assert isinstance(response, SiteMapResponse)
    assert "https://example.com/a" in response.links


@pytest.mark.asyncio
async def test_render_posts_url_and_parses_crawl_response():
    handler = _url_handler("/v1/render", _CRAWL_BODY)

    async with _served(handler) as client:
        response = await client.render(RenderRequest(url="https://example.com/"))
    assert isinstance(response, CrawlResponse)
    assert response.request_id == "abc"


@pytest.mark.asyncio
async def test_render_validator_refuses_both_url_and_urls():
    with pytest.raises(ValueError, match="exactly one of 'url' or 'urls'"):
        RenderRequest(url="https://example.com/", urls=["https://example.com/a"])


@pytest.mark.asyncio
async def test_policy_suggestions_gets_rollup():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/policy-suggestions"
        return httpx.Response(
            200,
            json={
                "records_examined": 1,
                "suggestions": [
                    {
                        "host": "example.com",
                        "rule": "denied_hosts",
                        "blocked_attempts": 1,
                        "observed_attempts": 1,
                        "classifications": ["host_denied"],
                        "signatures": ["s"],
                        "evidence": [],
                        "rationale": "r",
                    }
                ],
            },
        )

    async with _served(handler) as client:
        response = await client.policy_suggestions()
    assert isinstance(response, PolicySuggestionsResponse)
    assert response.records_examined == 1
    assert response.suggestions[0].host == "example.com"
    assert response.suggestions[0].rule == "denied_hosts"


@pytest.mark.asyncio
async def test_default_timeout_is_finite():
    client = CrawlutronClient()
    assert client._endpoint.timeout == 300.0


@pytest.mark.asyncio
async def test_transport_timeout_bounds_a_hang():
    """A server that accepts and never answers must end at the client timeout."""
    async with _hanging_server() as base_url:
        client = CrawlutronClient(base_url=base_url, timeout=1.0)
        try:
            with pytest.raises(CrawlutronTransportError):
                await asyncio.wait_for(client.crawl(CrawlRequest(url="https://example.com/")), timeout=5)
        finally:
            await client.aclose()


@pytest.mark.asyncio
async def test_wait_for_deadline_fires_while_still_accepted():
    """Deadline bound: kills single-fetch, doubled-deadline, no-poll, wrong-door mutants."""
    harness = DeadlineHarness()
    poll = harness.poll_handler(cost=0.1)
    attempts = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert request.method == "GET"
        assert request.url.path == "/v1/crawl/abc"
        return poll(request)

    async with _served(_handler, timing=harness.timing()) as client:
        with pytest.raises(CrawlutronTransportError) as excinfo:
            await asyncio.wait_for(client.wait_for("abc", poll_interval=0, max_wait=0.2), timeout=5)
    assert attempts == 2
    _assert_two_poll_attempts(harness)
    assert str(excinfo.value) == "crawl abc did not reach a terminal state within 0.2s"
