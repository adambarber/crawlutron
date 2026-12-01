"""The concrete transport port: JSON-RPC over the running service's ``POST /mcp``.

The library owns the tool contract and every model; this module owns only the wire
call and the typed refusal. There is no in-process fallback.
"""

from __future__ import annotations

import importlib.metadata
from collections.abc import Awaitable, Callable
from functools import partial

import httpx

from crawlutron.models.json_value import JsonValue
from crawlutron_mcp.constants import MCP_PROTOCOL_VERSION
from crawlutron_mcp.transport import ServiceRefusal

__all__ = ["HttpServiceTransport"]

#: The app's identity on the wire; the version is the installed wheel's, never a literal.
_CLIENT_NAME = "crawlutron-mcp-app"
_CLIENT_VERSION = importlib.metadata.version(_CLIENT_NAME)

#: A stateless relay sends one request per body; the id is its own and echoed back.
_REQUEST_ID = 1

#: The relay deadline. The service may legitimately take minutes on a deep crawl,
#: so this is the app's own ceiling, not a per-request tuning knob.
_TIMEOUT_SECONDS = 300.0


def _auth(api_key: str | None) -> dict[str, str]:
    """The wire client's one auth default; an unkeyed service admits anonymous callers."""
    return {} if api_key is None else {"X-API-Key": api_key}


def _tool_headers(name: str) -> dict[str, str]:
    """The MCP request metadata a stateless ``tools/call`` must carry."""
    return {
        "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
        "Mcp-Method": "tools/call",
        "Mcp-Name": name,
        "Accept": "application/json, text/event-stream",
    }


class HttpServiceTransport:
    """``ServiceTransport`` over HTTP: one ``tools/call`` per invocation."""

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        *,
        timeout: float = _TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout,
            headers=_auth(api_key),
            transport=transport,
        )

    async def aclose(self) -> None:
        """Release the wire client, so a short-lived relay does not leak connections."""
        await self._client.aclose()

    async def health(self) -> None:
        """Prove the service is reachable, or raise the refusal that names it.

        It is the same client and the same door the relay uses, so a transport
        proven healthy here cannot fail for a different reason on the first call.
        """
        await self._send("GET /health", partial(self._client.get, "/health"))

    async def _send(self, label: str, send: Callable[[], Awaitable[httpx.Response]]) -> httpx.Response:
        """One request, one refusal shape: a transport error and a non-200 answer alike."""
        try:
            response = await send()
        except httpx.HTTPError as error:
            raise ServiceRefusal(self._base_url, str(error)) from error
        if response.status_code != httpx.codes.OK:
            raise ServiceRefusal(self._base_url, f"{label} answered {response.status_code}")
        return response

    async def call_tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """Invoke one declared tool; return the service's own ``tools/call`` result.

        Nothing is re-shaped here: the result object the service answers with IS
        the contract, so the relay cannot drift from the service's own wire shape.
        """
        body = {
            "jsonrpc": "2.0",
            "id": _REQUEST_ID,
            "method": "tools/call",
            "params": {
                "name": name,
                "arguments": arguments,
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": MCP_PROTOCOL_VERSION,
                    "io.modelcontextprotocol/clientInfo": {
                        "name": _CLIENT_NAME,
                        "version": _CLIENT_VERSION,
                    },
                    "io.modelcontextprotocol/clientCapabilities": {},
                },
            },
        }
        post = partial(self._client.post, "/mcp", json=body, headers=_tool_headers(name))
        response = await self._send("POST /mcp", post)
        payload = response.json()
        result = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            detail = payload.get("error") if isinstance(payload, dict) else None
            raise ServiceRefusal(self._base_url, f"tools/call answered no result: {detail}")
        return result
