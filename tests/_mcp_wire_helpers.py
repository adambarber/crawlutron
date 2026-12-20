"""MCP wire-shape helpers shared by the MCP test suites.

Pure request/response construction and parsing; no test cases; on the support surface."""

from __future__ import annotations

from crawlutron.models.json_value import JsonValue

_PROTOCOL_VERSION = "2026-07-28"

_META: dict[str, JsonValue] = {
    "io.modelcontextprotocol/protocolVersion": _PROTOCOL_VERSION,
    "io.modelcontextprotocol/clientInfo": {"name": "test-client", "version": "1.0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


def _initialize_request(client_info: dict[str, JsonValue] | None = None) -> dict[str, JsonValue]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": _PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": client_info
            if client_info is not None
            else {"name": "real-client", "version": "1.0"},
        },
    }


def _body(
    method: str, *, params: dict[str, JsonValue] | None = None, request_id: int = 1
) -> dict[str, JsonValue]:
    # ``_META`` is copied per call so a test that mutates a request's _meta cannot poison siblings.
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": method,
        "params": {"_meta": {**_META}} if params is None else params,
    }


def _headers(body: dict[str, JsonValue], **overrides: str | None) -> dict[str, str]:
    headers = {
        "MCP-Protocol-Version": _PROTOCOL_VERSION,
        "Mcp-Method": str(body["method"]),
        "Accept": "application/json, text/event-stream",
    }
    params = body.get("params")
    if body.get("method") == "tools/call":
        assert isinstance(params, dict)
        headers["Mcp-Name"] = str(params.get("name", ""))
    for key, value in overrides.items():
        if value is None:
            headers.pop(key, None)
        else:
            headers[key] = value
    return headers


async def _mcp(client, body: dict[str, JsonValue], headers: dict[str, str | None] | None = None):
    return await client.post("/mcp", json=body, headers=_headers(body, **(headers or {})))


async def post_malformed_json(async_client):
    """POST an unparseable JSON body with the discovery method header."""
    return await async_client.post(
        "/mcp",
        content="{not json",
        headers={"MCP-Protocol-Version": _PROTOCOL_VERSION, "Mcp-Method": "server/discover"},
    )


def assert_advertised_tools(listing: dict[str, JsonValue], expected) -> None:
    tools = listing["tools"]
    assert isinstance(tools, list)
    advertised = {tool.get("name") for tool in tools if isinstance(tool, dict)}
    assert advertised == set(expected)


async def _assert_complete(
    client, body: dict[str, JsonValue], headers: dict[str, str | None] | None = None
) -> dict[str, JsonValue]:
    """Post one request, assert it succeeded, and return its result."""
    resp = await _mcp(client, body, headers)
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    assert isinstance(result, dict)
    assert result["resultType"] == "complete"
    return result


async def _assert_complete_tool(
    client,
    body: dict[str, JsonValue],
    headers: dict[str, str | None] | None = None,
    *,
    _check_error: bool = True,
) -> dict[str, JsonValue]:
    """Assert a completed *tool* result, and return it."""
    result = await _assert_complete(client, body, headers)
    if _check_error:
        assert result["isError"] is False, result
    return result


def _error_of(resp) -> dict[str, JsonValue]:
    """The JSON-RPC error object of a rejected request, checked to be a dict."""
    error = resp.json()["error"]
    assert isinstance(error, dict), resp.text
    return error


def _payload_dict(resp) -> dict[str, JsonValue]:
    """The response body as a dict, checked so the next read stays honest."""
    payload = resp.json()
    assert isinstance(payload, dict), resp.text
    return payload


def _member(payload: dict[str, JsonValue], key: str) -> dict[str, JsonValue]:
    """A dict-valued member of a wire payload or result, checked."""
    value = payload[key]
    assert isinstance(value, dict), (key, value)
    return value


def _error_code(payload: dict[str, JsonValue]) -> int:
    """The numeric code of an error envelope, checked so the read stays honest."""
    error = payload["error"]
    assert isinstance(error, dict), payload
    code = error["code"]
    assert isinstance(code, int) and not isinstance(code, bool), payload
    return code


def _result_of(payload: JsonValue) -> dict[str, JsonValue]:
    """The result object of an answered request; an error envelope fails the read."""
    assert isinstance(payload, dict), payload
    assert "error" not in payload, f"the request was refused: {payload}"
    result = payload["result"]
    assert isinstance(result, dict), result
    return result


async def _library_door(
    method: str, params: dict[str, JsonValue], *, name: str = "", settings=None
) -> tuple[int, JsonValue]:
    """Post one request at the library's dispatch, in process, with this revision's headers."""
    from crawlutron_mcp.server import handle_mcp_request

    body: dict[str, JsonValue] = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return await handle_mcp_request(
        body,
        protocol_version_header=_PROTOCOL_VERSION,
        method_header=method,
        name_header=name,
        settings=settings,
        shutdown_event=None,
    )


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
    import io
    import json
    import sys
    from typing import cast

    from crawlutron_mcp_app.server import serve

    out = io.StringIO()
    script = "".join(f"{json.dumps(message)}\n" for message in messages)
    monkeypatch.setattr(sys, "stdin", io.StringIO(script))
    monkeypatch.setattr(sys, "stdout", out)
    transport = _RecordingTransport()
    assert await serve(transport) == 0
    responses = [json.loads(line) for line in out.getvalue().splitlines()]
    return [cast("dict[str, JsonValue]", response) for response in responses], transport


def _meta(version: str | None = _PROTOCOL_VERSION) -> dict[str, JsonValue]:
    """The ``_meta`` block, optionally naming another protocol version."""
    meta: dict[str, JsonValue] = {
        "io.modelcontextprotocol/clientInfo": {"name": "test-client", "version": "1.0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    if version is not None:
        meta["io.modelcontextprotocol/protocolVersion"] = version
    return meta
