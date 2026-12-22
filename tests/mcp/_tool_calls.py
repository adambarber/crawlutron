"""Shared keyed tools/call helpers for the MCP tool suites."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast

import httpx
import pytest
from typing_extensions import TypedDict

from crawlutron_mcp.server import handle_mcp_request
from crawlutron_mcp.transport import ServiceRefusal
from crawlutron_mcp_app.http_transport import HttpServiceTransport
from crawlutron_sdk.wire import Endpoint
from tests._async_harnesses import issue_key

if TYPE_CHECKING:
    from httpx import AsyncClient

    from crawlutron.models.json_value import JsonValue


class ToolStructured(TypedDict, total=False):
    """The structured-content record a successful tools/call returns."""

    resultType: str
    isError: bool
    content: list[dict[str, object]]
    structuredContent: object


PROTOCOL = "2026-07-28"

META: dict[str, JsonValue] = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL,
    "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}

__all__ = [
    "KeyedToolCaller",
    "META",
    "PROTOCOL",
    "ToolStructured",
    "anonymous_tool_call",
    "handle_mcp_call",
    "issue_key",
    "service_refusal_text",
    "tool_call",
    "tool_error_text",
    "tool_structured",
]


class KeyedToolCaller:
    """One keyed caller's view of the MCP surface: structured results and tool errors."""

    client: AsyncClient
    secret: str

    async def structured(self, tool: str, arguments: dict[str, JsonValue]) -> ToolStructured:
        return await tool_structured(self.client, tool, arguments, key=self.secret)

    async def error_text(self, tool: str, arguments: dict[str, JsonValue]) -> str:
        return await tool_error_text(self.client, tool, arguments, key=self.secret)

    async def rest_json(self, method: str, path: str):
        """The REST door's JSON for one path, asserted 200 first."""
        rest = await getattr(self.client, method)(path, headers={"X-API-Key": self.secret})
        assert rest.status_code == 200, rest.text
        return rest.json()


def _mcp_headers(*, key: str, tool: str) -> dict[str, str]:
    return {
        "MCP-Protocol-Version": PROTOCOL,
        "Mcp-Method": "tools/call",
        "Mcp-Name": tool,
        "Accept": "application/json, text/event-stream",
        "X-API-Key": key,
    }


def service_transport(app):
    """The wire client over one in-process ASGI app."""
    return HttpServiceTransport(Endpoint("http://service", transport=httpx.ASGITransport(app=app)))


async def service_refusal_text(
    app, action: str, arguments: tuple[str, dict[str, JsonValue]] | None = None
) -> str:
    """Drive one transport action against a refusing app; return its refusal text."""
    transport = service_transport(app)
    try:
        with pytest.raises(ServiceRefusal) as refusal:
            if arguments is not None:
                name, payload = arguments
                await transport.call_tool(name, payload)
            else:
                await getattr(transport, action)()
    finally:
        await transport.aclose()
    return str(refusal.value)


async def tool_call(client: AsyncClient, tool: str, arguments: dict[str, JsonValue], *, key: str):
    """One keyed tools/call; returns the raw JSON-RPC result object."""
    response = await client.post(
        "/mcp",
        json=json.loads(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": arguments, "_meta": META},
                }
            )
        ),
        headers=_mcp_headers(key=key, tool=tool),
    )
    assert response.status_code == 200, response.text
    return response.json()["result"]


async def tool_structured(client: AsyncClient, tool: str, arguments: dict[str, JsonValue], *, key: str):
    result = await tool_call(client, tool, arguments, key=key)
    assert result["isError"] is False, result
    return result["structuredContent"]


async def anonymous_tool_call(
    client: AsyncClient, tool: str, arguments: dict[str, JsonValue] | None = None
) -> dict[str, JsonValue]:
    """One tools/call that carries no credential at all -- no ``X-API-Key`` header."""
    headers = _mcp_headers(key="", tool=tool)
    del headers["X-API-Key"]
    response = await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments or {}, "_meta": META},
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return cast("dict[str, JsonValue]", response.json()["result"])


async def tool_error_text(
    client: AsyncClient, tool: str, arguments: dict[str, JsonValue], *, key: str
) -> str:
    result = await tool_call(client, tool, arguments, key=key)
    assert result["isError"] is True, result
    return str(result["content"][0]["text"])


async def handle_mcp_call(
    name: str,
    arguments: dict[str, JsonValue],
    *,
    settings=None,
    shutdown_event=None,
    job_store=None,
    result_store=None,
) -> dict[str, JsonValue]:
    """One in-process tools/call through handle_mcp_request; returns the parsed result."""
    body: dict[str, JsonValue] = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments, "_meta": META},
    }
    status, payload = await handle_mcp_request(
        body,
        protocol_version_header=PROTOCOL,
        method_header="tools/call",
        name_header=name,
        settings=settings,
        shutdown_event=shutdown_event,
        job_store=job_store,
        result_store=result_store,
    )
    assert status == 200
    assert isinstance(payload, dict)
    result = payload["result"]
    assert isinstance(result, dict)
    return result
