"""#1543 Wave 3: the MCP app relays the REAL service's tool contract, byte-identically.

Every case runs against a live app instance serving ``POST /mcp`` (the sanctioned
keyed harness), not a mock: the service is the sole enforcement chokepoint.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from crawlutron.models.json_value import JsonValue
from crawlutron_mcp.protocol import error_response
from crawlutron_mcp.registry import TOOL_SPECS
from crawlutron_mcp.transport import ServiceRefusal
from crawlutron_mcp_app import server as app_server
from crawlutron_mcp_app.http_transport import HttpServiceTransport
from crawlutron_mcp_app.server import dispatch
from crawlutron_sdk.wire import Endpoint
from tests._quota_harness import service_client
from tests.mcp._tool_calls import META, issue_key, tool_call

_SECRET_URL = "http://user:supersecret@evil.example.com/x?token=tok999"
_MASKED_URL = "http://[REDACTED]@evil.example.com/x?token=[REDACTED]"


class _ServedTransport:
    """``ServiceTransport`` over the sanctioned in-process app client (real ASGI)."""

    def __init__(self, client, key: str) -> None:
        self._client = client
        self._key = key

    async def call_tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return await tool_call(self._client, name, arguments, key=self._key)


def _request(tool: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
    return {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments, "_meta": META},
    }


def _result(response: dict[str, JsonValue] | None) -> dict[str, JsonValue]:
    """The JSON-RPC result object, narrowed from the envelope's ``JsonValue`` union."""
    assert response is not None, "an id-bearing request is always answered"
    result = response["result"]
    assert isinstance(result, dict), response
    return result


def _error(response: dict[str, JsonValue] | None) -> dict[str, JsonValue]:
    """The JSON-RPC error object, likewise narrowed."""
    assert response is not None, "an id-bearing request is always answered"
    error = response["error"]
    assert isinstance(error, dict), response
    return error


def _error_data(response: dict[str, JsonValue] | None) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    """The JSON-RPC error object and its object-valued data."""
    error = _error(response)
    data = error["data"]
    assert isinstance(data, dict), error
    return error, data


def _error_payload(code: int, message: str, data: JsonValue = None) -> dict[str, JsonValue]:
    """One service JSON-RPC error body, with data only when the service sent some."""
    return error_response(None, code, message, data)


@pytest.fixture
async def served(tmp_path: Path) -> AsyncGenerator[tuple[object, str]]:
    """A real /mcp service app plus one issued keyed caller."""
    async with service_client(tmp_path, routers={"mcp": _mcp_router(), "keys": _keys_router()}) as (
        client,
        _job_store,
        _keys,
    ):
        yield client, await issue_key(client)


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("admit", {"url": "https://example.com/"}),
        ("list_jobs", {}),
    ],
)
async def test_the_app_relays_the_service_answer_byte_identically(served, tool, arguments) -> None:
    """The app's structured content equals the service's own tools/call answer."""
    client, key = served
    service = await tool_call(client, tool, arguments, key=key)
    relayed = await dispatch(_request(tool, arguments), _ServedTransport(client, key))
    assert _result(relayed)["structuredContent"] == service["structuredContent"]
    assert _result(relayed)["isError"] is service["isError"]


async def test_the_app_relays_a_typed_refusal_as_is(served) -> None:
    """A service refusal keeps its envelope: the app never rewrites the error shape."""
    client, key = served
    service = await tool_call(client, "delete_job", {"job_id": "missing"}, key=key)
    assert service["isError"] is True
    relayed = await dispatch(_request("delete_job", {"job_id": "missing"}), _ServedTransport(client, key))
    # #2238: neither door adds structuredContent to an error result, so the text is the shape.
    assert "structuredContent" not in service, service
    assert "structuredContent" not in _result(relayed), relayed
    assert _result(relayed)["content"] == service["content"]


async def test_the_local_methods_answer_from_the_library(served) -> None:
    """discover/list are the library's own answers: no relay, no service round trip."""
    client, key = served
    transport = _ServedTransport(client, key)
    ceremony: dict[str, JsonValue] = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "server/discover",
        "params": {"_meta": META},
    }
    discover = await dispatch(ceremony, transport)
    listing_body: dict[str, JsonValue] = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/list",
        "params": {"_meta": META},
    }
    listing = await dispatch(listing_body, transport)
    assert _result(discover)["resultType"] == "complete"
    tools = _result(listing)["tools"]
    assert isinstance(tools, list)
    advertised = {tool.get("name") for tool in tools if isinstance(tool, dict)}
    assert advertised == {spec.name for spec in TOOL_SPECS}


async def test_an_error_result_and_a_success_differ_only_in_structured_content(served) -> None:
    """Kills a shaped error result: structuredContent must satisfy the declared outputSchema.

    Mutants: emitting the envelope on isError reds the refusal half; dropping structured
    content on a success reds the success half (#2238).
    """
    client, key = served
    refused = await tool_call(client, "delete_job", {"job_id": "missing"}, key=key)
    admitted = await tool_call(client, "list_jobs", {}, key=key)
    assert refused["isError"] is True and "structuredContent" not in refused, refused
    assert admitted["isError"] is False and isinstance(admitted["structuredContent"], dict), admitted


async def test_an_unknown_tool_is_refused_locally(served) -> None:
    """The tool list is the library's: an unregistered name never reaches the service."""
    client, key = served
    relayed = await dispatch(_request("no_such_tool", {}), _ServedTransport(client, key))
    assert relayed is not None, "an id-bearing request is always answered"
    assert _error(relayed)["code"] == -32602
    assert relayed["id"] == 7


async def test_the_http_transport_relays_over_the_real_wire(tmp_path: Path) -> None:
    """The relay's own wire code runs: its headers, its ``_meta``, and ``POST /mcp``."""
    served_apps: list[FastAPI] = []
    async with service_client(
        tmp_path,
        routers={"mcp": _mcp_router(), "keys": _keys_router()},
        wire=served_apps.append,
    ) as (client, _job_store, _keys):
        key = await issue_key(client)
        relay = HttpServiceTransport(
            Endpoint(
                "http://service",
                key,
                transport=httpx.ASGITransport(app=served_apps[0]),
            )
        )
        try:
            relayed = await relay.call_tool("list_jobs", {})
        finally:
            await relay.aclose()
        direct = await tool_call(client, "list_jobs", {}, key=key)
    assert relayed["structuredContent"] == direct["structuredContent"]
    assert relayed["isError"] is direct["isError"]


async def test_an_unreachable_service_is_a_typed_refusal_naming_it() -> None:
    """No in-process substitute: a dead address raises the refusal that names it."""
    transport = HttpServiceTransport(Endpoint("http://127.0.0.1:1", timeout=2.0))
    try:
        with pytest.raises(ServiceRefusal) as refusal:
            await transport.call_tool("admit", {"url": "https://example.com/"})
    finally:
        await transport.aclose()
    assert "http://127.0.0.1:1" in str(refusal.value)
    assert refusal.value.code == "service_unreachable"


async def test_the_refusal_is_what_the_loop_renders() -> None:
    """An unreachable service reaches the caller as the JSON-RPC internal error, loudly."""
    transport = HttpServiceTransport(Endpoint("http://127.0.0.1:1", timeout=2.0))
    try:
        relayed = await dispatch(_request("admit", {"url": "https://example.com/"}), transport)
    finally:
        await transport.aclose()
    assert _error(relayed)["code"] == -32603
    assert "127.0.0.1:1" in str(_error(relayed)["message"])


class _FixedApp:
    """An ASGI stub answering one fixed status, raw body and headers."""

    def __init__(self, status: int, body: bytes, headers: dict[str, str]) -> None:
        self._status = status
        self._headers = headers
        self._body = body

    async def __call__(self, scope, receive, send) -> None:
        raw_headers = [(b"content-type", b"application/json")]
        raw_headers += [(key.lower().encode(), value.encode()) for key, value in self._headers.items()]
        await send({"type": "http.response.start", "status": self._status, "headers": raw_headers})
        await send({"type": "http.response.body", "body": self._body})


async def _refuse_and_relay(
    status: int,
    payload: dict[str, JsonValue] | None = None,
    headers: dict[str, str] | None = None,
    *,
    raw_body: bytes | None = None,
) -> tuple[ServiceRefusal, dict[str, JsonValue]]:
    """Call and dispatch once against a fixed non-200 answer; return refusal and reply."""
    body = raw_body if raw_body is not None else json.dumps(payload or {}).encode()
    app = _FixedApp(status, body, headers or {})
    wire = HttpServiceTransport(Endpoint("http://service", transport=httpx.ASGITransport(app=app)))
    try:
        with pytest.raises(ServiceRefusal) as refusal:
            await wire.call_tool("admit", {"url": "https://example.com/"})
        relayed = await dispatch(_request("admit", {"url": "https://example.com/"}), wire)
    finally:
        await wire.aclose()
    assert relayed is not None, "an id-bearing request is always answered"
    return refusal.value, relayed


@pytest.mark.parametrize(
    ("status", "rpc_code", "machine", "message"),
    [
        (429, -31002, "throttled", "Too many requests; retry later"),
        (401, -31001, "invalid_api_key", "Unknown or revoked API key"),
    ],
)
async def test_a_non_200_jsonrpc_error_keeps_the_service_verdict(status, rpc_code, machine, message) -> None:
    """A non-200 JSON-RPC error keeps its code, remedy and Retry-After, not -32603."""
    payload = _error_payload(rpc_code, message, {"code": machine})
    headers = {"Retry-After": "60"} if status == 429 else {}
    refusal, relayed = await _refuse_and_relay(status, payload, headers)
    assert refusal.status == status
    assert refusal.rpc_code == rpc_code
    assert refusal.code == machine
    assert refusal.message == message
    assert message in str(refusal)
    assert str(status) in str(refusal)
    if status == 429:
        assert refusal.retry_after == 60
        assert "60" in str(refusal)
    assert relayed["id"] == 7
    error = _error(relayed)
    assert error["code"] == rpc_code
    assert error["message"] == message
    data = error["data"]
    assert isinstance(data, dict)
    assert data["code"] == machine
    if status == 429:
        assert data["retry_after"] == 60
    else:
        assert "retry_after" not in data


async def test_a_non_200_protocol_error_is_re_emitted_not_laundered() -> None:
    """A 400 protocol error passes its code, message and caller id through untouched."""
    payload = _error_payload(-32600, "Invalid Request")
    refusal, relayed = await _refuse_and_relay(400, payload)
    assert refusal.rpc_code == -32600
    assert refusal.message == "Invalid Request"
    assert relayed["id"] == 7
    error = _error(relayed)
    assert error["code"] == -32600
    assert error["message"] == "Invalid Request"
    assert "data" not in error


@pytest.mark.parametrize(
    ("raw_body", "marker"),
    [
        (b"<html>bad gateway</html>", "bad gateway"),
        (b"[1, 2, 3]", "not a JSON object"),
    ],
)
async def test_a_non_json_or_non_object_non_200_body_is_answered_with_the_internal_refusal(
    raw_body, marker
) -> None:
    """A 502 whose body cannot be decoded stays the plain -32603 naming the status."""
    refusal, relayed = await _refuse_and_relay(502, raw_body=raw_body)
    assert refusal.status is None
    assert refusal.rpc_code is None
    assert "POST /mcp tools/call answered 502" in str(refusal)
    assert marker not in str(refusal)
    error = _error(relayed)
    assert error["code"] == -32603
    assert "answered 502" in str(error["message"])
    assert marker not in str(error["message"])


async def test_a_429_without_error_data_still_carries_retry_after() -> None:
    """A service error with no data still surfaces the Retry-After window and nothing else."""
    payload = _error_payload(-31002, "Too many requests; retry later")
    refusal, relayed = await _refuse_and_relay(429, payload, {"Retry-After": "60"})
    assert refusal.data is None
    error, data = _error_data(relayed)
    assert error["code"] == -31002
    assert data == {"retry_after": 60}


async def test_a_429_with_a_date_retry_after_keeps_the_raw_header_text() -> None:
    """A non-integer Retry-After (an HTTP date) travels raw in text, attribute and data."""
    date = "Wed, 21 Oct 2026 07:28:00 GMT"
    payload = _error_payload(-31002, "Too many requests; retry later", {"code": "throttled"})
    refusal, relayed = await _refuse_and_relay(429, payload, {"Retry-After": date})
    assert refusal.retry_after == date
    assert date in str(refusal)
    error, data = _error_data(relayed)
    assert error["code"] == -31002
    assert data["code"] == "throttled"
    assert data["retry_after"] == date


async def test_a_429_masks_credentials_in_its_message_data_and_retry_after() -> None:
    """Userinfo and query tokens never survive a refusal's text, data or Retry-After."""
    payload = _error_payload(
        -31002,
        f"Too many requests; see {_SECRET_URL}",
        {"code": "throttled", "hint": _SECRET_URL, "nested": [_SECRET_URL, {"also": _SECRET_URL}]},
    )
    refusal, relayed = await _refuse_and_relay(429, payload, {"Retry-After": _SECRET_URL})
    assert "supersecret" not in str(refusal)
    assert "tok999" not in str(refusal)
    assert refusal.retry_after == _MASKED_URL
    assert isinstance(refusal.data, dict)
    assert refusal.data["hint"] == _MASKED_URL
    assert refusal.data["nested"] == [_MASKED_URL, {"also": _MASKED_URL}]
    error, data = _error_data(relayed)
    assert error["code"] == -31002
    assert "supersecret" not in json.dumps(relayed)
    assert "tok999" not in json.dumps(relayed)
    assert data["hint"] == _MASKED_URL
    assert data["retry_after"] == _MASKED_URL
    assert data["nested"] == [_MASKED_URL, {"also": _MASKED_URL}]


async def test_a_non_dict_error_data_survives_a_retry_after_header() -> None:
    """A scalar service error.data is preserved by name beside retry_after, masked."""
    payload = _error_payload(-31002, "Too many requests; retry later", f"quota exhausted; see {_SECRET_URL}")
    refusal, relayed = await _refuse_and_relay(429, payload, {"Retry-After": "60"})
    assert refusal.data == f"quota exhausted; see {_MASKED_URL}"
    error, data = _error_data(relayed)
    assert error["code"] == -31002
    assert data["retry_after"] == 60
    assert data["service_data"] == f"quota exhausted; see {_MASKED_URL}"
    assert "supersecret" not in json.dumps(relayed)


class _UnusedTransport:
    """A transport a local method never calls."""

    async def call_tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        raise AssertionError("local method never reaches the transport")


async def test_dispatch_refuses_a_non_object_envelope(monkeypatch) -> None:
    """A shaper returning a non-object envelope raises TypeError, never relays it silently."""
    monkeypatch.setattr(app_server, "result_response", lambda *_args, **_kwargs: ["not", "an", "object"])
    body: dict[str, JsonValue] = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/list",
        "params": {"_meta": META},
    }
    with pytest.raises(TypeError, match="envelope"):
        await dispatch(body, _UnusedTransport())


async def test_an_empty_service_error_message_is_relayed_empty() -> None:
    """An empty service message is not replaced by the refusal's trailing summary text."""
    payload = _error_payload(-31001, "", {"code": "invalid_api_key"})
    refusal, relayed = await _refuse_and_relay(401, payload)
    assert refusal.message == ""
    error = _error(relayed)
    assert error["code"] == -31001
    assert error["message"] == ""


def _mcp_router():
    from crawlutron_rest.api.mcp_router import router

    return router


def _keys_router():
    from crawlutron_rest.api.keys_router import router

    return router
