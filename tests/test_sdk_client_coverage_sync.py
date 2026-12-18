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
from tests._sdk_coverage_bodies import (
    _CAPABILITIES_BODY,
    _HOSTILE_REQUEST_IDS,
    _accepted_handler,
    _assert_two_poll_attempts,
    _boom_handler,
    _health_handler,
    _path_recording_handler,
    _sync_client,
)
from tests.sdk.deadline_harness import DeadlineHarness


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

    client = _sync_client(_boom_handler)
    try:
        with pytest.raises(CrawlutronTransportError, match="boom"):
            client.ready()
    finally:
        client.close()


def test_sync_crawl_async_returns_accepted():
    """The sync crawl_async door returns the accepted handle."""

    client = _sync_client(_accepted_handler)
    try:
        accepted = client.crawl_async(CrawlRequest(url="https://example.com/"))
    finally:
        client.close()
    assert isinstance(accepted, CrawlAccepted)
    assert accepted.request_id == "abc"


def test_sync_health_returns_response():
    """Sync health returns a typed HealthResponse."""

    client = _sync_client(_health_handler)
    try:
        response = client.health()
    finally:
        client.close()
    assert isinstance(response, HealthResponse)
    assert response.status == "healthy"


def test_sync_client_as_context_manager():
    """The sync client supports the context-manager protocol: __enter__ and __exit__ run."""

    with _sync_client(_health_handler) as client:
        response = client.health()
    assert response.status == "healthy"


def test_sync_wait_for_transport_error_raises():
    """A sync transport error mid-poll is re-raised while budget remains."""

    client = _sync_client(_boom_handler)
    try:
        with pytest.raises(CrawlutronTransportError, match="boom"):
            client.wait_for("abc", poll_interval=0, max_wait=60)
    finally:
        client.close()


def test_sync_wait_for_timeout():
    """Sync budget expiry names the bound; kills doubled-deadline, no-poll, lost-bound mutants."""

    harness = DeadlineHarness()
    poll = harness.poll_handler(cost=0.1)
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert (request.method, request.url.path) == ("GET", "/v1/crawl/abc")
        return poll(request)

    client = _sync_client(handler, timing=harness.timing())
    try:
        with pytest.raises(CrawlutronTransportError) as excinfo:
            client.wait_for("abc", poll_interval=0, max_wait=0.2)
    finally:
        client.close()
    assert attempts == 2
    _assert_two_poll_attempts(harness)
    assert str(excinfo.value) == "crawl abc did not reach a terminal state within 0.2s"


def test_sync_wait_for_quotes_request_id_path():
    """Hostile request ids stay one encoded path segment for sync; kills unquoted-path mutants."""
    harness = DeadlineHarness()
    seen: list[bytes] = []

    client = _sync_client(_path_recording_handler(seen), timing=harness.timing())
    try:
        for request_id, _ in _HOSTILE_REQUEST_IDS:
            response = client.wait_for(request_id, max_wait=5)
            assert response.request_id == "abc"
    finally:
        client.close()
    assert seen == [expected for _, expected in _HOSTILE_REQUEST_IDS]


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
        return httpx.Response(200, json=_CAPABILITIES_BODY)

    client = _sync_client(handler)
    try:
        response = client.capabilities()
    finally:
        client.close()
    assert response.service == "crawlutron"
