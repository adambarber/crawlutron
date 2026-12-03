"""Coverage pins for the SDK client's sync error branches."""

from __future__ import annotations

import httpx
import pytest

from crawlutron_sdk import CrawlutronClientSync
from crawlutron_sdk._deadline import Timing
from crawlutron_sdk.errors import CrawlutronTransportError
from crawlutron_sdk.models import (
    AdmitRequest,
    CrawlAccepted,
    CrawlRequest,
    HealthResponse,
)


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


def test_sync_client_as_context_manager():
    """The sync client supports the context-manager protocol: __enter__ and __exit__ run."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "healthy"})

    with _sync_client(handler) as client:
        response = client.health()
    assert response.status == "healthy"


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


def test_sync_wait_for_transport_error_crosses_deadline_is_timeout():
    """A slow fetch that advances the clock past the deadline surfaces as the timeout, not 'boom'."""

    now = [0.0]

    def clock():
        return now[0]

    def handler(request: httpx.Request) -> httpx.Response:
        now[0] += 10.0  # the fetch crosses the deadline
        raise httpx.ConnectError("boom", request=request)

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
