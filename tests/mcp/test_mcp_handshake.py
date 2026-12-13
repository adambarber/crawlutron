"""The MCP handshake and the arguments boundary every client meets before a tool.

Both doors are driven raw over their own transport: the stdio app through a
scripted stdin, the library's streamable-HTTP dispatch in process.
"""

from __future__ import annotations

import io
import json
import sys
from typing import cast

from crawlutron.models.json_value import JsonValue
from crawlutron_mcp import constants
from crawlutron_mcp.constants import MCP_PROTOCOL_VERSION, MCP_SERVER_NAME
from crawlutron_mcp.server import call_tool, handle_mcp_request
from crawlutron_mcp_app.server import serve
from tests._mcp_wire_helpers import _META, _PROTOCOL_VERSION, _body

#: The five JSON-RPC standard members (-32700..-32600); -32604 and its neighbours are not members.
_STANDARD_MEMBERS = frozenset({-32700, -32600, -32601, -32602, -32603})

#: The MCP spec's reserved sub-range, both ends inclusive (-32099..-32020).
_MCP_BAND = range(-32099, -32019)

#: JSON-RPC's implementation-defined share of the same band (-32019..-32000).
_IMPLEMENTATION_BAND = range(-32019, -31999)

#: The MCP members this server's own transport contract implements.
_MCP_MEMBERS = frozenset({-32020, -32022})


def _error_code(payload: dict[str, JsonValue]) -> int:
    """The numeric code of an error envelope, checked so the read stays honest."""
    error = payload["error"]
    assert isinstance(error, dict), payload
    code = error["code"]
    assert isinstance(code, int) and not isinstance(code, bool), payload
    return code


def _undefined_code(value: int) -> bool:
    """True when a numeric constant sits in no defined band or invents an MCP member."""
    if value in _STANDARD_MEMBERS:
        return False
    if value in _MCP_BAND:
        return value not in _MCP_MEMBERS
    return value not in _IMPLEMENTATION_BAND


class _RecordingTransport:
    """The stdio relay's seam: records what reached the tool layer, answers empty."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, JsonValue]]] = []

    async def call_tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """Record one relayed tool call and answer with an empty, successful result."""
        self.calls.append((name, arguments))
        return {"content": [], "isError": False, "structuredContent": {}}


async def _stdio_exchange(
    monkeypatch, messages: list[dict[str, JsonValue]]
) -> tuple[list[dict[str, JsonValue]], _RecordingTransport]:
    """Drive the stdio loop with newline-framed JSON-RPC; return its answers and the relay."""
    out = io.StringIO()
    script = "".join(f"{json.dumps(message)}\n" for message in messages)
    monkeypatch.setattr(sys, "stdin", io.StringIO(script))
    monkeypatch.setattr(sys, "stdout", out)
    transport = _RecordingTransport()
    assert await serve(transport) == 0
    responses = [json.loads(line) for line in out.getvalue().splitlines()]
    return [cast("dict[str, JsonValue]", response) for response in responses], transport


async def _library(method: str, params: dict[str, JsonValue], *, name: str = "") -> tuple[int, JsonValue]:
    """Post one request at the library's dispatch, in process, with its headers."""
    body: dict[str, JsonValue] = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return await handle_mcp_request(
        body,
        protocol_version_header=_PROTOCOL_VERSION,
        method_header=method,
        name_header=name,
        settings=None,
        shutdown_event=None,
    )


def _params(**members: JsonValue) -> dict[str, JsonValue]:
    """The handshake members plus the ``_meta`` block this revision requires."""
    return {**members, "_meta": {**_META}}


def _result(payload: JsonValue) -> dict[str, JsonValue]:
    """The result object of an answered request, checked so member reads stay honest."""
    assert isinstance(payload, dict), payload
    assert "error" not in payload, f"the request was refused: {payload}"
    result = payload["result"]
    assert isinstance(result, dict), result
    return result


def _assert_greeting(result: dict[str, JsonValue], version: str) -> None:
    """The three members a client needs from initialize, each asserted by shape."""
    assert result["protocolVersion"] == version, result
    capabilities = result["capabilities"]
    assert isinstance(capabilities, dict), capabilities
    assert "tools" in capabilities, capabilities
    server = result["serverInfo"]
    assert isinstance(server, dict), server
    assert server["name"] == MCP_SERVER_NAME, server
    assert server["version"], server


async def test_the_stdio_greeting_negotiates_the_version_and_names_the_server(monkeypatch) -> None:
    """Kills routing initialize to -32601: it is the first request of every session."""
    request = _body("initialize", params=_params(protocolVersion=_PROTOCOL_VERSION))
    responses, transport = await _stdio_exchange(monkeypatch, [request])
    assert len(responses) == 1, "an id-bearing initialize always gets one answer"
    _assert_greeting(_result(responses[0]), _PROTOCOL_VERSION)
    assert transport.calls == [], "initialize is a protocol answer, never a tool call"


async def test_the_stdio_offers_our_latest_version_to_a_client_we_do_not_speak(monkeypatch) -> None:
    """Kills a blind echo: an unsupported request version falls back to our latest."""
    request = _body("initialize", params=_params(protocolVersion="1999-01-01"))
    responses, _ = await _stdio_exchange(monkeypatch, [request])
    _assert_greeting(_result(responses[0]), MCP_PROTOCOL_VERSION)


async def test_the_greeting_picks_between_echoing_and_our_latest(monkeypatch) -> None:
    """Kills "always the client's" and "always our first": one rule, both directions."""
    import crawlutron_mcp.server as library

    monkeypatch.setattr(library, "SUPPORTED_PROTOCOL_VERSIONS", ["2026-07-28", "2099-01-01"])
    _, echoed = await _library("initialize", _params(protocolVersion="2026-07-28"))
    _assert_greeting(_result(echoed), "2026-07-28")
    _, latest = await _library("initialize", _params(protocolVersion="1999-01-01"))
    _assert_greeting(_result(latest), "2099-01-01")


async def test_the_stdio_ping_answers_an_empty_result(monkeypatch) -> None:
    """Kills a ping that carries a tool result or the unknown-method refusal."""
    responses, _ = await _stdio_exchange(monkeypatch, [_body("ping")])
    assert len(responses) == 1
    result = _result(responses[0])
    assert set(result) - {"_meta"} == set(), f"the spec's ping result is empty: {result}"


async def test_the_stdio_accepts_the_initialized_notification_silently(monkeypatch) -> None:
    """Kills answering a notification: it has no id, so it gets no response line."""
    notification: dict[str, JsonValue] = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    responses, _ = await _stdio_exchange(monkeypatch, [notification, _body("ping", request_id=7)])
    assert len(responses) == 1, f"the notification was answered: {responses}"
    assert responses[0]["id"] == 7


async def test_the_stdio_reaches_the_tool_when_a_call_omits_arguments(monkeypatch) -> None:
    """Kills the isinstance gate: ``arguments`` is optional, so the relay sees ``{}``."""
    body = _body("tools/call", params={"name": "list_jobs", "_meta": {**_META}})
    responses, transport = await _stdio_exchange(monkeypatch, [body])
    _result(responses[0])
    assert transport.calls == [("list_jobs", {})], transport.calls


async def test_the_stdio_accepts_a_null_arguments_member(monkeypatch) -> None:
    """Kills a truthiness check: an explicit null is the omitted-arguments call."""
    body = _body("tools/call", params={"name": "list_jobs", "arguments": None, "_meta": {**_META}})
    responses, transport = await _stdio_exchange(monkeypatch, [body])
    _result(responses[0])
    assert transport.calls == [("list_jobs", {})], transport.calls


async def test_the_stdio_refuses_a_non_object_arguments_member(monkeypatch) -> None:
    """Kills a widened gate: optional is not arbitrary, so a string stays -32602."""
    body = _body("tools/call", params={"name": "list_jobs", "arguments": "https://x/", "_meta": {**_META}})
    responses, transport = await _stdio_exchange(monkeypatch, [body])
    error = responses[0]["error"]
    assert isinstance(error, dict), responses[0]
    assert error["code"] == -32602, responses[0]
    assert transport.calls == [], "a refused shape never reaches the tool layer"


async def test_the_stdio_emits_only_spec_defined_error_codes(monkeypatch) -> None:
    """Kills an invented code and a collapse onto one code: the set is exact.

    Mutants: any emitter answering an undefined code reds the equality; answering
    every refusal with one code reds it too.
    """
    script: list[dict[str, JsonValue]] = [
        {"jsonrpc": "2.0", "id": True, "method": "ping"},
        _body("resources/list", request_id=3),
        _body("tools/call", params={"name": "no_such_tool", "arguments": {}}, request_id=4),
    ]
    responses, _ = await _stdio_exchange(monkeypatch, script)
    codes = {_error_code(response) for response in responses if "error" in response}
    assert codes == {-32600, -32601, -32602}, f"the refusals are not per-class: {sorted(codes)}"


def test_no_protocol_constant_invents_a_code_in_the_spec_reserved_range() -> None:
    """Kills an invented member, a stray code, and a band too narrow to see either.

    Mutants: THROTTLED = -32029 reds the reserved band; a code outside every
    band reds the boundary check; a one-value band passes both.
    """
    numeric = {
        name: value
        for name, value in vars(constants).items()
        if isinstance(value, int) and not isinstance(value, bool) and value < 0
    }
    offenders = sorted(f"{name} = {value}" for name, value in numeric.items() if _undefined_code(value))
    assert not offenders, (
        "a code sits in no JSON-RPC-defined band or invents a member of the spec's "
        "reserved sub-range -32099..-32020: " + ", ".join(offenders)
    )
    assert _MCP_MEMBERS <= set(numeric.values()), (
        "the census must see the spec's own codes, or it measures nothing"
    )
    assert all(_undefined_code(code) for code in (-32029, -31001, -32500, -32604)), (
        "the census must know the offending shapes, or it measures nothing"
    )


async def test_the_library_greeting_negotiates_the_version_and_names_the_server() -> None:
    """Kills a handshake only the stdio app serves: the library owns the protocol."""
    status, payload = await _library("initialize", _params(protocolVersion=_PROTOCOL_VERSION))
    assert status == 200, payload
    _assert_greeting(_result(payload), _PROTOCOL_VERSION)


async def test_the_library_offers_our_latest_version_to_a_client_we_do_not_speak() -> None:
    """Kills a blind echo on the HTTP door too: the same negotiation, one owner."""
    status, payload = await _library("initialize", _params(protocolVersion="1999-01-01"))
    assert status == 200, payload
    _assert_greeting(_result(payload), MCP_PROTOCOL_VERSION)


async def test_the_library_ping_answers_an_empty_result() -> None:
    """Kills a ping served as discover: the liveness answer carries no roster."""
    status, payload = await _library("ping", _params())
    assert status == 200, payload
    result = _result(payload)
    assert set(result) - {"_meta"} == set(), f"the spec's ping result is empty: {result}"


async def test_the_library_accepts_the_initialized_notification_with_no_reply() -> None:
    """Kills a 400 on the notification: it is accepted and drained, never answered."""
    notification: dict[str, JsonValue] = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    status, payload = await handle_mcp_request(
        notification,
        protocol_version_header=None,
        method_header=None,
        name_header=None,
        settings=None,
        shutdown_event=None,
    )
    assert status == 202, payload
    assert payload is None, payload


async def test_the_library_reaches_the_tool_when_a_call_omits_arguments() -> None:
    """Kills the same isinstance gate in the library: the tool answers for its own args."""
    status, payload = await _library("tools/call", _params(name="admit"), name="admit")
    assert status == 200, payload
    result = _result(payload)
    assert result["isError"] is True, "admit needs a url, so its own validation answers here"
    structured = result["structuredContent"]
    assert isinstance(structured, dict), structured
    assert structured["code"] == "validation_error", structured


async def test_the_library_emits_only_spec_defined_error_codes() -> None:
    """Kills an invented or collapsed code on the HTTP door: the set is exact.

    Mutants: answering an unknown method with -32602, or the envelope refusal with
    -32601, reds the equality just as an invented member does.
    """
    script: list[dict[str, JsonValue]] = [
        {"jsonrpc": "1.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "id": True, "method": "ping"},
        _body("resources/list", request_id=3),
        _body("tools/call", params=_params(name="no_such_tool", arguments={}), request_id=4),
    ]
    codes: set[int] = set()
    for body in script:
        status, payload = await _library_body(body)
        assert status >= 200, payload
        assert isinstance(payload, dict), payload
        assert "error" in payload, f"the request was answered: {payload}"
        codes.add(_error_code(payload))
    assert codes == {-32600, -32601, -32602}, f"the refusals are not per-class: {sorted(codes)}"


async def _library_body(body: dict[str, JsonValue]) -> tuple[int, JsonValue]:
    """Post one already-built body at the library door with this revision's headers."""
    params = body.get("params")
    return await handle_mcp_request(
        body,
        protocol_version_header=_PROTOCOL_VERSION,
        method_header=cast("str | None", body.get("method")),
        name_header=str(params.get("name", "")) if isinstance(params, dict) else None,
        settings=None,
        shutdown_event=None,
    )


async def test_both_doors_refuse_a_non_object_params_member(monkeypatch) -> None:
    """Kills the silent {} coercion on either door: malformed params is a -32602.

    Mutant: replacing the refusal with ``params = {}`` makes initialize answer a
    greeting to a request whose params are not an object.
    """
    malformed: dict[str, JsonValue] = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": ["2026-07-28"],
    }
    responses, transport = await _stdio_exchange(monkeypatch, [malformed])
    error = responses[0]["error"]
    assert isinstance(error, dict) and error["code"] == -32602, responses[0]
    assert transport.calls == [], transport.calls
    status, payload = await _library_body(malformed)
    assert status == 400, payload
    assert isinstance(payload, dict), payload
    assert _error_code(payload) == -32602, payload


async def test_the_library_greeting_falls_back_when_the_version_is_not_a_string() -> None:
    """Kills an echo of any value: a numeric or absent version gets our latest.

    Mutant: echoing ``params["protocolVersion"]`` unchecked puts ``7`` on the wire.
    """
    numeric_version = await _library("initialize", _params(protocolVersion=7))
    _assert_greeting(_result(numeric_version[1]), MCP_PROTOCOL_VERSION)
    absent_version = await _library("initialize", _params())
    _assert_greeting(_result(absent_version[1]), MCP_PROTOCOL_VERSION)


async def test_the_library_answers_a_real_client_initialize_without_custom_headers() -> None:
    """Kills a handshake only pre-shaped requests reach: a real first request has no _meta.

    Mutant: running ``_validate_transport`` for every method refuses this body with
    -32020, so the handshake is unobservable from a real client.
    """
    body: dict[str, JsonValue] = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": _PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "real-client", "version": "1.0"},
        },
    }
    status, payload = await handle_mcp_request(
        body,
        protocol_version_header=None,
        method_header=None,
        name_header=None,
        settings=None,
        shutdown_event=None,
    )
    assert status == 200, payload
    _assert_greeting(_result(payload), _PROTOCOL_VERSION)


async def test_the_library_still_refuses_a_mismatched_method_header_on_initialize() -> None:
    """Kills a blanket bypass: a header the client DID send must still name the method.

    Mutant: returning early for initialize without comparing the header accepts a
    request routed as ``tools/call`` and answered as a greeting.
    """
    status, payload = await handle_mcp_request(
        _body("initialize", params=_params(protocolVersion=_PROTOCOL_VERSION)),
        protocol_version_header=_PROTOCOL_VERSION,
        method_header="tools/call",
        name_header=None,
        settings=None,
        shutdown_event=None,
    )
    assert status == 400, payload
    assert isinstance(payload, dict), payload
    assert _error_code(payload) == -32020, payload


async def test_the_library_accepts_a_null_arguments_member_and_reaches_the_tool() -> None:
    """Kills ``params.get("arguments", {})``: an explicit null must reach the tool.

    Mutant: the default-argument form refuses a null member with -32602, while the
    omitted-arguments row stays green because its default fires.
    """
    status, payload = await _library("tools/call", _params(name="admit", arguments=None), name="admit")
    assert status == 200, payload
    result = _result(payload)
    assert result["isError"] is True, "admit needs a url, so its own validation answers here"


async def test_the_library_refuses_a_non_object_arguments_member() -> None:
    """Kills a deleted isinstance gate: a string crashes the tool model instead of -32602.

    Mutant: without the gate, ``request_model(**"https://x/")`` raises TypeError,
    which the catch-all turns into a 500 internal error rather than a typed refusal.
    """
    status, payload = await _library(
        "tools/call", _params(name="admit", arguments="https://x/"), name="admit"
    )
    assert status == 200, payload
    assert isinstance(payload, dict), payload
    assert _error_code(payload) == -32602, payload


async def test_the_library_refuses_a_non_string_tool_name_at_the_tool_door() -> None:
    """Kills a fallthrough to a registry lookup with a non-string name.

    Mutant: an unhashable name reaches ``TOOLS_BY_NAME.get`` and raises TypeError
    out of the tool door, where the isinstance gate answers a typed refusal.
    """
    payload = await call_tool(1, {"name": ["x"]}, None, None)
    assert isinstance(payload, dict), payload
    assert _error_code(payload) == -32602, payload
