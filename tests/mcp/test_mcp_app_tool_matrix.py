"""#1543 Wave 3: the app reaches EVERY registered tool over the service's ``POST /mcp``.

The matrix runs the app's own HTTP transport against the real keyed app, so a tool
that the wire refuses is a red here rather than a surprise for a client at runtime.
"""

from __future__ import annotations

import io
import json
import sys
from collections.abc import AsyncGenerator, Callable, Sequence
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
from crawlutron_mcp_app import __main__ as entry
from crawlutron_mcp_app.http_transport import HttpServiceTransport
from crawlutron_mcp_app.server import dispatch, serve
from crawlutron_sdk.wire import Endpoint
from tests._quota_harness import mcp_crawl_keys_routers, service_client
from tests.mcp._tool_calls import META, issue_key, service_refusal_text, tool_call


def _method_arguments(method: str) -> tuple[str, dict[str, JsonValue]] | None:
    """The tool name and payload a method call passes, or None for a no-arg method."""
    return ("admit", {"url": "https://example.com/"}) if method == "call_tool" else None


#: One deterministic argument set per registered tool. State-free refusals and
#: validation refusals only: a mutating call would answer a fresh id each time.
TOOL_ARGUMENTS: dict[str, dict[str, JsonValue]] = {
    "admit": {"url": "https://example.com/"},
    "explain_url": {"url": "https://example.com/"},
    "explain_run": {"request_id": "missing"},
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
    from tests._mcp_wire_helpers import assert_advertised_tools

    assert_advertised_tools(listing, TOOLS_BY_NAME)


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
    message = await service_refusal_text(_RefusingApp(), method, _method_arguments(method))
    assert "answered 503" in message
    assert "http://service" in message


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


#: 200 answers the relay invited and cannot read: interstitial, empty, stream framing,
#: cut payload, non-envelope value, and 10k-deep brackets that exhaust the decoder.
_UNRELAYABLE_BODIES: dict[str, tuple[bytes, str]] = {
    "captive-portal": (b"<html><body>Sign in to use this network</body></html>", "answered a non-JSON body"),
    "empty": (b"", "answered a non-JSON body"),
    "sse": (b'event: message\ndata: {"jsonrpc": "2.0", "id": 1}\n\n', "answered a non-JSON body"),
    "truncated": (b'{"jsonrpc": "2.0", "id": 1, "result": {"content', "answered a non-JSON body"),
    "json-list": (b'[{"jsonrpc": "2.0", "id": 1, "result": {}}]', "answered no result: not a JSON object"),
    "deep-nesting": (b"[" * 10000 + b"]" * 10000, "answered a non-JSON body"),
}


@pytest.mark.parametrize("framing", sorted(_UNRELAYABLE_BODIES))
@pytest.mark.parametrize("method", ["call_tool", "discover", "list_tools"])
async def test_a_200_with_an_unrelayable_body_is_the_typed_refusal(framing, method) -> None:
    """A 200 is no promise of JSON: one unreadable answer is the typed refusal, not a raise."""
    body, needle = _UNRELAYABLE_BODIES[framing]
    message = await service_refusal_text(_BodyApp(body), method, _method_arguments(method))
    assert needle in message
    assert "http://service" in message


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


async def _serve_app(monkeypatch, app, requests: str) -> tuple[list[str], int]:
    """Run serve over scripted stdin against one ASGI app; return output lines and exit."""
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(requests))
    monkeypatch.setattr(sys, "stdout", stdout)
    wire = HttpServiceTransport(Endpoint("http://service", transport=httpx.ASGITransport(app=app)))
    try:
        code = await serve(wire)
    finally:
        await wire.aclose()
    return stdout.getvalue().splitlines(), code


async def _serve_scripted(
    monkeypatch, answers: Sequence[tuple[int, bytes]], request_ids: Sequence[int | str]
) -> list[str]:
    """Serve one tools/call per id against scripted answers; assert exit 0 and one line each."""
    requests = "".join(json.dumps(_tool_call_body(request_id)) + "\n" for request_id in request_ids)
    lines, code = await _serve_app(monkeypatch, _ScriptedRelayApp(answers), requests)
    assert code == 0
    assert len(lines) == len(request_ids), lines
    return lines


_POISONED_RESULT = (
    b'{"jsonrpc": "2.0", "id": 1, "result": {"content": [], '
    b'"structuredContent": {"value": NaN, "poison": "service-payload"}, "isError": false}}'
)
_INFINITY_RESULT = (
    b'{"jsonrpc": "2.0", "id": 1, "result": {"content": [], '
    b'"structuredContent": {"value": Infinity, "poison": "service-payload"}, "isError": false}}'
)
_POISONED_ERROR_DATA = (
    b'{"jsonrpc": "2.0", "id": 1, "error": {"code": -32042, "message": "boom", '
    b'"data": {"value": NaN, "poison": "service-payload"}}}'
)
_INFINITY_ERROR_DATA = (
    b'{"jsonrpc": "2.0", "id": 1, "error": {"code": -32042, "message": "boom", '
    b'"data": {"value": Infinity, "poison": "service-payload"}}}'
)
_POISONED_ANSWERS: dict[str, tuple[int, bytes]] = {
    "nan-result": (200, _POISONED_RESULT),
    "infinity-result": (200, _INFINITY_RESULT),
    "nan-error-data": (500, _POISONED_ERROR_DATA),
    "infinity-error-data": (500, _INFINITY_ERROR_DATA),
}
_RELAY_RESULT = (
    b'{"jsonrpc": "2.0", "id": 1, "result": {"content": [], '
    b'"structuredContent": {"tool": "admit"}, "isError": false}}'
)


class _ScriptedRelayApp:
    """An ASGI stub: healthy handshake, then scripted tools/call answers in order."""

    def __init__(self, answers: Sequence[tuple[int, bytes]] = ((200, _POISONED_RESULT),)) -> None:
        self._answers = tuple(answers)
        self._calls = 0

    async def __call__(self, scope, receive, send) -> None:
        method = dict(scope["headers"]).get(b"mcp-method", b"").decode("ascii")
        if scope["path"] == "/health":
            status, body = 200, b"{}"
        elif method == "server/discover":
            status, body = 200, json.dumps(result_response(1, discover_result())).encode()
        elif method == "tools/list":
            status, body = 200, json.dumps(result_response(1, tools_list_result())).encode()
        else:
            status, body = self._answers[min(self._calls, len(self._answers) - 1)]
            self._calls += 1
        headers = [(b"content-type", b"application/json")]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})


def _error_envelope(request_id: int | str, code: int, message: str) -> dict[str, JsonValue]:
    """The exact JSON-RPC error envelope a refused stdio call answers with."""
    return {"jsonrpc": "2.0", "error": {"code": code, "message": message}, "id": request_id}


def _assert_served(line: str, request_id: int) -> None:
    """Assert one relayed line is the healthy tools/call answer for ``request_id``."""
    served = json.loads(line)
    assert served["id"] == request_id
    result = served["result"]
    assert result["structuredContent"] == {"tool": "admit"}
    assert result["isError"] is False
    assert "error" not in served


@pytest.mark.parametrize("framing", sorted(_UNRELAYABLE_BODIES))
async def test_the_stdio_loop_survives_an_unrelayable_answer(monkeypatch, framing) -> None:
    """Each unreadable answer gets one exact -32603 line per id: the loop keeps serving, exits 0.

    Kills R1 (no guard writes zero lines) and R7 (deep nesting raises RecursionError out of serve).
    """
    body, suffix = _UNRELAYABLE_BODIES[framing]
    requests = "".join(json.dumps(_tool_call_body(request_id)) + "\n" for request_id in (7, 8))
    lines, code = await _serve_app(monkeypatch, _BodyApp(body), requests)
    assert code == 0
    assert len(lines) == 2, lines
    message = f"crawlutron service unreachable at http://service: POST /mcp tools/call {suffix}"
    assert [json.loads(line) for line in lines] == [
        _error_envelope(7, INTERNAL_ERROR, message),
        _error_envelope(8, INTERNAL_ERROR, message),
    ]


async def test_the_stdio_loop_serves_the_call_after_a_deeply_nested_answer(monkeypatch) -> None:
    """A 20KB bracket answer gives one -32603, then the next call is served normally.

    Kills R7: catching only ValueError lets RecursionError escape serve and turn into exit 3.
    """
    body, suffix = _UNRELAYABLE_BODIES["deep-nesting"]
    lines = await _serve_scripted(monkeypatch, [(200, body), (200, _RELAY_RESULT)], (7, 8))
    message = f"crawlutron service unreachable at http://service: POST /mcp tools/call {suffix}"
    assert json.loads(lines[0]) == _error_envelope(7, INTERNAL_ERROR, message)
    _assert_served(lines[1], 8)


@pytest.mark.parametrize("poison", sorted(_POISONED_ANSWERS))
@pytest.mark.parametrize("failing_id", [0, "", 7, "req-7"])
async def test_the_stdio_loop_answers_a_poisoned_envelope_with_its_id(
    monkeypatch, poison, failing_id
) -> None:
    """A poisoned answer gives one exact -32603 with its id, then serves the next call.

    Kills R1 (no guard), R2a and R2b (code/id), R3 (payload text), R5 and R6 (falsy id -> null/0).
    """
    requests = (failing_id, 8)
    answers = [_POISONED_ANSWERS[poison], (200, _RELAY_RESULT)]
    lines = await _serve_scripted(monkeypatch, answers, requests)
    assert json.loads(lines[0]) == _error_envelope(failing_id, INTERNAL_ERROR, "Internal error")
    assert "nan" not in lines[0].lower(), lines[0]
    assert "infinity" not in lines[0].lower(), lines[0]
    assert "service-payload" not in lines[0], lines[0]
    _assert_served(lines[1], 8)


async def test_the_stdio_loop_survives_back_to_back_poisoned_answers(monkeypatch) -> None:
    """Two poisoned answers in a row each get their own exact -32603, then a healthy call.

    Kills R1 and R2b on the second consecutive refusal: a one-shot guard loses the session.
    """
    requests = (3, 4, 5)
    answers = [
        _POISONED_ANSWERS["nan-result"],
        _POISONED_ANSWERS["infinity-error-data"],
        (200, _RELAY_RESULT),
    ]
    lines = await _serve_scripted(monkeypatch, answers, requests)
    assert [json.loads(line) for line in lines[:2]] == [
        _error_envelope(3, INTERNAL_ERROR, "Internal error"),
        _error_envelope(4, INTERNAL_ERROR, "Internal error"),
    ]
    _assert_served(lines[2], 5)


def test_the_entry_point_services_a_poisoned_envelope_without_exiting_three(monkeypatch) -> None:
    """The real entry point answers a poisoned result and exits 0 on EOF, never 3.

    Kills R4: letting the emission refusal reach _start turns this into exit 3.
    """
    out = io.StringIO()
    err = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(_tool_call_body(11)) + "\n"))
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    app = _ScriptedRelayApp()
    monkeypatch.setattr(
        entry,
        "HttpServiceTransport",
        lambda _endpoint: HttpServiceTransport(
            Endpoint("http://service", transport=httpx.ASGITransport(app=app))
        ),
    )
    assert entry.main(["--base-url", "http://service"]) == 0
    assert "crawlutron-mcp:" not in err.getvalue(), err.getvalue()
    lines = out.getvalue().splitlines()
    assert len(lines) == 1, lines
    assert json.loads(lines[0]) == _error_envelope(11, INTERNAL_ERROR, "Internal error")


def _tool_call_body(request_id: int | str) -> dict[str, JsonValue]:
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
