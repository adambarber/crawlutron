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
from crawlutron_mcp.registry import TOOL_SPECS
from crawlutron_mcp.transport import ServiceRefusal
from crawlutron_mcp_app.http_transport import HttpServiceTransport
from crawlutron_mcp_app.server import dispatch
from crawlutron_sdk.wire import Endpoint
from tests._quota_harness import service_client
from tests.mcp._tool_calls import META, issue_key, tool_call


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
    """An ASGI stub answering one fixed status, JSON body and headers."""

    def __init__(self, status: int, payload: dict[str, JsonValue], headers: dict[str, str] | None = None):
        self._status = status
        self._payload = payload
        self._headers = headers or {}

    async def __call__(self, scope, receive, send) -> None:
        raw_headers = [(b"content-type", b"application/json")]
        raw_headers += [(key.lower().encode(), value.encode()) for key, value in self._headers.items()]
        await send({"type": "http.response.start", "status": self._status, "headers": raw_headers})
        await send({"type": "http.response.body", "body": json.dumps(self._payload).encode()})


async def _refuse_and_relay(
    status: int, payload: dict[str, JsonValue], headers: dict[str, str] | None = None
) -> tuple[ServiceRefusal, dict[str, JsonValue]]:
    """Call and dispatch once against a fixed non-200 answer; return refusal and reply."""
    wire = HttpServiceTransport(
        Endpoint("http://service", transport=httpx.ASGITransport(app=_FixedApp(status, payload, headers)))
    )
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
    payload: dict[str, JsonValue] = {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": rpc_code, "message": message, "data": {"code": machine}},
    }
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
    payload: dict[str, JsonValue] = {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": "Invalid Request"},
    }
    refusal, relayed = await _refuse_and_relay(400, payload)
    assert refusal.rpc_code == -32600
    assert refusal.message == "Invalid Request"
    assert relayed["id"] == 7
    error = _error(relayed)
    assert error["code"] == -32600
    assert error["message"] == "Invalid Request"
    assert "data" not in error


def _mcp_router():
    from crawlutron_rest.api.mcp_router import router

    return router


def _keys_router():
    from crawlutron_rest.api.keys_router import router

    return router
