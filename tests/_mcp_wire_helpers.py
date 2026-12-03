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


def _body(
    method: str, *, params: dict[str, JsonValue] | None = None, request_id: int = 1
) -> dict[str, JsonValue]:
    # ``_META`` is copied per call so a test that mutates a request's _meta cannot poison siblings.
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": method,
        "params": params or {"_meta": {**_META}},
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
