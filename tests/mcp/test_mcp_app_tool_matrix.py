"""#1543 Wave 3: the app reaches EVERY registered tool over the service's ``POST /mcp``.

The matrix runs the app's own HTTP transport against the real keyed app, so a tool
that the wire refuses is a red here rather than a surprise for a client at runtime.
"""

from __future__ import annotations

import io
import json
import sys
from collections.abc import AsyncGenerator, Callable
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from crawlutron.models.json_value import JsonValue
from crawlutron_mcp.constants import INTERNAL_ERROR
from crawlutron_mcp.protocol import result_response
from crawlutron_mcp.registry import TOOLS_BY_NAME
from crawlutron_mcp.server import discover_result, tools_list_result
from crawlutron_mcp.transport import ServiceRefusal
from crawlutron_mcp_app.http_transport import HttpServiceTransport
from crawlutron_mcp_app.server import dispatch, serve
from crawlutron_sdk.wire import Endpoint
from tests._quota_harness import mcp_crawl_keys_routers, service_client
from tests.mcp._tool_calls import META, issue_key, tool_call

#: One deterministic argument set per registered tool. State-free refusals and
#: validation refusals only: a mutating call would answer a fresh id each time.
TOOL_ARGUMENTS: dict[str, dict[str, JsonValue]] = {
    "admit": {"url": "https://example.com/"},
    "search": {},
    "crawl": {},
    "crawl_and_extract": {},
    "map": {},
    "render": {},
    "read_crawl_result": {"request_id": "missing"},
    "read_crawl_trace": {"request_id": "missing"},
    "create_job": {},
    "list_jobs": {},
    "get_job": {"job_id": "missing"},
    "control_job": {"job_id": "missing", "action": "cancel"},
    "delete_job": {"job_id": "missing"},
    "policy_suggestions": {},
    "register_watch": {},
    "list_watches": {},
    "get_watch": {"watch_id": "missing"},
    "delete_watch": {"watch_id": "missing"},
}


@pytest.fixture
async def served(tmp_path: Path) -> AsyncGenerator[tuple[object, str, FastAPI]]:
    """A real ``/mcp`` service app, one issued keyed caller, and the app itself."""
    apps: list[FastAPI] = []
    async with service_client(
        tmp_path,
        routers=mcp_crawl_keys_routers(),
        with_results=True,
        with_watches=True,
        wire=apps.append,
    ) as (client, _job_store, _keys):
        yield client, await issue_key(client), apps[0]


@pytest.fixture
async def relay(served) -> AsyncGenerator[Callable[[], HttpServiceTransport]]:
    """A factory for the app's real wire client, addressed at the served app."""
    _client, key, app = served

    def build() -> HttpServiceTransport:
        return HttpServiceTransport(Endpoint("http://service", key, transport=httpx.ASGITransport(app=app)))

    yield build


def test_the_matrix_names_every_registered_tool() -> None:
    """A tool with no matrix row would be unproven, so the table and roster agree."""
    assert TOOLS_BY_NAME, "the tool registry is empty: the matrix would prove nothing"
    assert set(TOOL_ARGUMENTS) == set(TOOLS_BY_NAME), (
        "the wire matrix drifted from the tool registry: "
        f"missing={sorted(set(TOOLS_BY_NAME) - set(TOOL_ARGUMENTS))} "
        f"stale={sorted(set(TOOL_ARGUMENTS) - set(TOOLS_BY_NAME))}"
    )


@pytest.mark.parametrize("tool", sorted(TOOL_ARGUMENTS))
async def test_every_registered_tool_answers_identically_over_the_wire(served, relay, tool) -> None:
    """The relay's own client reaches each tool, and its answer is the service's answer."""
    client, key, _app = served
    arguments = TOOL_ARGUMENTS[tool]
    wire = relay()
    try:
        relayed = await wire.call_tool(tool, arguments)
    finally:
        await wire.aclose()
    assert relayed == await tool_call(client, tool, arguments, key=key)
    assert relayed["resultType"] == "complete"
    assert "isError" in relayed and "content" in relayed


@pytest.mark.parametrize(
    ("method", "in_process"),
    [("discover", discover_result), ("list_tools", tools_list_result)],
)
async def test_the_library_answers_travel_the_wire_unchanged(relay, method, in_process) -> None:
    """discover/list are the library's own answers, and the service returns them intact."""
    wire = relay()
    try:
        fetched = await getattr(wire, method)()
    finally:
        await wire.aclose()
    expected = result_response(1, in_process())
    assert isinstance(expected, dict)
    assert fetched == expected["result"]


async def test_the_wire_advertises_the_whole_tool_roster(relay) -> None:
    """The service's tools/list names every tool the app relays, and nothing more."""
    wire = relay()
    try:
        listing = await wire.list_tools()
    finally:
        await wire.aclose()
    tools = listing["tools"]
    assert isinstance(tools, list)
    advertised = {tool.get("name") for tool in tools if isinstance(tool, dict)}
    assert advertised == set(TOOLS_BY_NAME)


@pytest.mark.parametrize(
    ("method", "arguments"),
    [("call_tool", ("admit", {"url": "https://example.com/"})), ("discover", None), ("list_tools", None)],
)
async def test_an_unreachable_service_refuses_every_method(method, arguments) -> None:
    """No method has an in-process substitute: a dead address is the typed refusal."""
    wire = HttpServiceTransport(Endpoint("http://127.0.0.1:1", timeout=2.0))
    try:
        with pytest.raises(ServiceRefusal) as refusal:
            if arguments is None:
                await getattr(wire, method)()
            else:
                await wire.call_tool(*arguments)
    finally:
        await wire.aclose()
    assert "http://127.0.0.1:1" in str(refusal.value)


@pytest.mark.parametrize("method", ["call_tool", "discover", "list_tools"])
async def test_a_service_error_status_refuses_every_method(method) -> None:
    """A non-200 answer is the same typed refusal whichever method asked."""
    wire = HttpServiceTransport(Endpoint("http://service", transport=httpx.ASGITransport(app=_RefusingApp())))
    try:
        with pytest.raises(ServiceRefusal) as refusal:
            if method == "call_tool":
                await wire.call_tool("admit", {"url": "https://example.com/"})
            else:
                await getattr(wire, method)()
    finally:
        await wire.aclose()
    assert "answered 503" in str(refusal.value)
    assert "http://service" in str(refusal.value)


async def test_a_real_service_401_is_relayed_with_its_code(served) -> None:
    """The service's own 401 body reaches the caller as -31001, not -32603."""
    _client, _key, app = served
    wire = HttpServiceTransport(
        Endpoint("http://service", "not-a-real-key", transport=httpx.ASGITransport(app=app))
    )
    try:
        relayed = await dispatch(_tool_call_body(7), wire)
    finally:
        await wire.aclose()
    assert relayed is not None
    assert relayed["id"] == 7
    error = relayed["error"]
    assert isinstance(error, dict)
    assert error["code"] == -31001
    assert error["message"] == "Unknown or revoked API key"
    data = error["data"]
    assert isinstance(data, dict)
    assert data["code"] == "invalid_api_key"


class _RefusingApp:
    """An ASGI stub answering 503 to everything: the non-200 half of the one error door."""

    async def __call__(self, scope, receive, send) -> None:
        await send({"type": "http.response.start", "status": 503, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})


@pytest.mark.parametrize(
    ("base_url", "expected"), [("http://service", "http://service"), ("http://service/", "http://service")]
)
async def test_the_transport_names_the_service_it_relays_for(base_url, expected) -> None:
    """The refusal names the address a caller configured, without a doubled slash."""
    wire = HttpServiceTransport(Endpoint(base_url))
    try:
        assert wire.base_url == expected
    finally:
        await wire.aclose()


#: 200 answers the relay invited and cannot read: an interstitial, an empty body, a stream
#: framing (the request advertises ``text/event-stream``), a cut payload, a non-envelope value.
_UNRELAYABLE_BODIES: dict[str, tuple[bytes, str]] = {
    "captive-portal": (b"<html><body>Sign in to use this network</body></html>", "non-JSON body"),
    "empty": (b"", "non-JSON body"),
    "sse": (b'event: message\ndata: {"jsonrpc": "2.0", "id": 1}\n\n', "non-JSON body"),
    "truncated": (b'{"jsonrpc": "2.0", "id": 1, "result": {"content', "non-JSON body"),
    "json-list": (b'[{"jsonrpc": "2.0", "id": 1, "result": {}}]', "no result"),
}


@pytest.mark.parametrize("framing", sorted(_UNRELAYABLE_BODIES))
@pytest.mark.parametrize("method", ["call_tool", "discover", "list_tools"])
async def test_a_200_with_an_unrelayable_body_is_the_typed_refusal(framing, method) -> None:
    """A 200 is no promise of JSON: one unreadable answer is the typed refusal, not a raise."""
    body, needle = _UNRELAYABLE_BODIES[framing]
    wire = HttpServiceTransport(Endpoint("http://service", transport=httpx.ASGITransport(app=_BodyApp(body))))
    try:
        with pytest.raises(ServiceRefusal) as refusal:
            if method == "call_tool":
                await wire.call_tool("admit", {"url": "https://example.com/"})
            else:
                await getattr(wire, method)()
    finally:
        await wire.aclose()
    assert needle in str(refusal.value)
    assert "http://service" in str(refusal.value)


@pytest.mark.parametrize("framing", sorted(_UNRELAYABLE_BODIES))
async def test_an_unrelayable_answer_is_an_error_envelope_not_a_dead_server(framing) -> None:
    """The app's own door answers one bad relayed call with an error envelope, never a raise."""
    body, _needle = _UNRELAYABLE_BODIES[framing]
    wire = HttpServiceTransport(Endpoint("http://service", transport=httpx.ASGITransport(app=_BodyApp(body))))
    try:
        response = await dispatch(_tool_call_body(7), wire)
    finally:
        await wire.aclose()
    assert response is not None, "an id-bearing request is always answered"
    error = response["error"]
    assert isinstance(error, dict)
    assert error["code"] == INTERNAL_ERROR
    assert "http://service" in str(error["message"])


async def test_the_stdio_loop_survives_an_unrelayable_answer(monkeypatch) -> None:
    """One bad relayed call is one error line: the loop keeps serving and exits 0, never 3."""
    body, _needle = _UNRELAYABLE_BODIES["empty"]
    stdout = io.StringIO()
    requests = "".join(json.dumps(_tool_call_body(request_id)) + "\n" for request_id in (7, 8))
    monkeypatch.setattr(sys, "stdin", io.StringIO(requests))
    monkeypatch.setattr(sys, "stdout", stdout)
    wire = HttpServiceTransport(Endpoint("http://service", transport=httpx.ASGITransport(app=_BodyApp(body))))
    try:
        assert await serve(wire) == 0
    finally:
        await wire.aclose()
    lines = stdout.getvalue().splitlines()
    assert len(lines) == 2, lines
    assert all(str(INTERNAL_ERROR) in line for line in lines), lines


def _tool_call_body(request_id: int) -> dict[str, JsonValue]:
    """One ``tools/call`` request body, as the loop would decode it."""
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": "admit", "arguments": {"url": "https://example.com/"}, "_meta": META},
    }


class _BodyApp:
    """An ASGI stub answering 200 with one fixed body: the invited-but-unreadable class."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    async def __call__(self, scope, receive, send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": self._body})
