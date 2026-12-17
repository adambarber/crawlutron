"""The CLI wire: the SDK's construction door, auth map and transport errors.

The CLI is a thin client; these tests pin that it reuses ``crawlutron_sdk.wire``.
"""

from __future__ import annotations

import httpx
import pytest

from crawlutron.discovery.links import WELL_KNOWN_LINK
from crawlutron_cli.__main__ import EXIT_SUCCESS, run_crawl
from crawlutron_cli.client import CrawlClient, TransportError
from crawlutron_sdk import wire
from crawlutron_sdk.errors import CrawlutronTransportError
from tests.cli._contract_fixture import CAPABILITIES, CAPABILITIES_PATH, WELL_KNOWN

SERVICE_BASE = "http://service.example"
DEFAULT_URL = "http://127.0.0.1/page"


def _capture_response(request: httpx.Request, capture: list[httpx.Request]) -> httpx.Response:
    """Record the crawl request; answer the discovery doors first so none lands in capture."""
    if request.url.path == WELL_KNOWN_LINK:
        return httpx.Response(200, json=WELL_KNOWN)
    if request.url.path == CAPABILITIES_PATH:
        return httpx.Response(200, json=CAPABILITIES)
    capture.append(request)
    return httpx.Response(200, content=b"{}", headers={"content-type": "application/json"})


def _inject_mock_transport(monkeypatch, transport: httpx.MockTransport) -> None:
    """Patch httpx.Client (shared by CrawlClient and wire) so the built client dials ``transport``."""
    import crawlutron_cli.client as client_module

    real = client_module.httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = transport
        return real(*args, **kwargs)

    monkeypatch.setattr(client_module.httpx, "Client", patched)


def _refusing_transport(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


def _ok_crawl(base_url: str, api_key: str | None) -> tuple[int, list[httpx.Request]]:
    """Dial one crawl with a recording transport and return its status and requests."""
    capture: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda request: _capture_response(request, capture))
    with CrawlClient(
        base_url=base_url, api_key=api_key, timeout=5.0, client=httpx.Client(transport=transport)
    ) as client:
        status = client.crawl({}).status_code
    return status, capture


def test_the_cli_client_normalises_the_base_url_through_the_wire_door(monkeypatch):
    """A trailing slash is wire's to strip: the CLI must call the door, not re-derive the rule."""
    calls: list[str] = []
    real = wire.normalized_base_url

    def recording(base_url: str) -> str:
        calls.append(base_url)
        return real(base_url)

    monkeypatch.setattr(wire, "normalized_base_url", recording)
    status, capture = _ok_crawl(SERVICE_BASE + "/", None)
    assert status == 200
    assert calls == [SERVICE_BASE + "/"]
    assert str(capture[0].url) == f"{SERVICE_BASE}/v1/crawl"


def test_the_cli_client_sends_the_wire_auth_map(monkeypatch):
    """The header name and value are wire's: the CLI carries no X-API-Key literal."""
    calls: list[str | None] = []
    real = wire.api_key_headers

    def recording(api_key: str | None) -> dict[str, str]:
        calls.append(api_key)
        return real(api_key)

    monkeypatch.setattr(wire, "api_key_headers", recording)
    status, capture = _ok_crawl(SERVICE_BASE, "k3y")
    assert status == 200
    assert calls == ["k3y"]
    assert capture[0].headers["x-api-key"] == "k3y"


def test_the_cli_client_keeps_an_empty_key_unset():
    """An empty key stays anonymous on the CLI edge, as it did before the wire door."""
    status, capture = _ok_crawl(SERVICE_BASE, "")
    assert status == 200
    assert "x-api-key" not in capture[0].headers


@pytest.mark.parametrize(("api_key", "expected"), [("k3y", "k3y"), ("", None)])
def test_the_built_cli_client_comes_from_the_wire_door(monkeypatch, api_key, expected):
    """The client=None path delegates to wire.sync_client with the normalised URL and the key."""
    calls: list[tuple[str, str | None, float]] = []
    real = wire.sync_client

    def recording(base_url, key=None, timeout=None, transport=None):
        calls.append((base_url, key, timeout))
        return real(base_url, key, timeout, transport)

    monkeypatch.setattr(wire, "sync_client", recording)
    with CrawlClient(base_url=SERVICE_BASE + "/", api_key=api_key, timeout=5.0):
        pass
    assert calls == [(SERVICE_BASE, expected, 5.0)]


def test_the_cli_transport_error_is_the_sdk_transport_error():
    """One refusal vocabulary: the CLI error maps onto CrawlutronTransportError."""
    transport = httpx.MockTransport(_refusing_transport)
    with CrawlClient(
        base_url=SERVICE_BASE, api_key=None, timeout=5.0, client=httpx.Client(transport=transport)
    ) as client:
        with pytest.raises(TransportError) as caught:
            client.crawl({"url": DEFAULT_URL})
    assert isinstance(caught.value, CrawlutronTransportError)


def test_the_client_exposes_no_dead_health_door():
    """Mutant killed: keeping a liveness method only tests and nothing in the CLI calls."""
    assert not hasattr(CrawlClient, "health")


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("crawl", ({"url": DEFAULT_URL},)),
        ("admit", ({"url": DEFAULT_URL},)),
        ("result", ("r1",)),
        ("trace", ("r1",)),
    ],
)
def test_every_cli_method_maps_a_transport_refusal(method, arguments):
    """Each of the four live doors maps httpx's refusal onto the one SDK error type."""
    transport = httpx.MockTransport(_refusing_transport)
    with CrawlClient(
        base_url=SERVICE_BASE, api_key=None, timeout=5.0, client=httpx.Client(transport=transport)
    ) as client:
        with pytest.raises(TransportError) as caught:
            getattr(client, method)(*arguments)
    assert isinstance(caught.value, CrawlutronTransportError)


def test_api_key_sent_as_x_api_key_header(monkeypatch):
    """The --key flag is the only header source: run_crawl reads it and the
    constructed client sends X-API-Key; nothing is preset on the client."""
    capture: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda request: _capture_response(request, capture))
    _inject_mock_transport(monkeypatch, transport)
    code = run_crawl([DEFAULT_URL, "--key", "secret-key"], client=None)
    assert code == EXIT_SUCCESS
    assert capture[0].headers.get("x-api-key") == "secret-key"


def test_api_key_from_env(monkeypatch):
    """CRAWLUTRON_API_KEY is the only header source: run_crawl reads it from the
    env and the constructed client sends X-API-Key; nothing is preset."""
    monkeypatch.setenv("CRAWLUTRON_API_KEY", "env-key")
    capture: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda request: _capture_response(request, capture))
    _inject_mock_transport(monkeypatch, transport)
    code = run_crawl([DEFAULT_URL], client=None)
    assert code == EXIT_SUCCESS
    assert capture[0].headers.get("x-api-key") == "env-key"


def test_api_key_empty_sends_no_header(monkeypatch):
    """--key "" sends no X-API-Key header: the empty key is falsy, so the
    request proceeds unauthenticated and the service answers 401."""
    monkeypatch.setenv("CRAWLUTRON_API_KEY", "")
    capture: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda request: _capture_response(request, capture))
    _inject_mock_transport(monkeypatch, transport)
    code = run_crawl([DEFAULT_URL, "--key", ""], client=None)
    assert code == EXIT_SUCCESS
    assert "x-api-key" not in capture[0].headers


def test_api_key_whitespace_is_unset(monkeypatch):
    """--key " " is unset: it falls back to the env key, never an empty header."""
    monkeypatch.delenv("CRAWLUTRON_API_KEY", raising=False)
    capture: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda request: _capture_response(request, capture))
    _inject_mock_transport(monkeypatch, transport)
    code = run_crawl([DEFAULT_URL, "--key", " "], client=None)
    assert code == EXIT_SUCCESS
    assert "x-api-key" not in capture[0].headers
    monkeypatch.setenv("CRAWLUTRON_API_KEY", "env-key")
    assert run_crawl([DEFAULT_URL, "--key", " "], client=None) == EXIT_SUCCESS
    assert capture[-1].headers.get("x-api-key") == "env-key"
