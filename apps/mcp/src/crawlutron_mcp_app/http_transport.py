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

#: The three methods the stateless endpoint serves; the relay speaks all of them.
_METHOD_DISCOVER = "server/discover"
_METHOD_TOOLS_LIST = "tools/list"
_METHOD_TOOLS_CALL = "tools/call"

#: The relay deadline. The service may legitimately take minutes on a deep crawl,
#: so this is the app's own ceiling, not a per-request tuning knob.
_TIMEOUT_SECONDS = 300.0


def _auth(api_key: str | None) -> dict[str, str]:
    """The wire client's one auth default; an unkeyed service admits anonymous callers."""
    return {} if api_key is None else {"X-API-Key": api_key}


def _meta() -> dict[str, JsonValue]:
    """The per-request ``_meta`` a stateless MCP request must carry."""
    return {
        "io.modelcontextprotocol/protocolVersion": MCP_PROTOCOL_VERSION,
        "io.modelcontextprotocol/clientInfo": {
            "name": _CLIENT_NAME,
            "version": _CLIENT_VERSION,
        },
        "io.modelcontextprotocol/clientCapabilities": {},
    }


def _headers(method: str, name: str | None = None) -> dict[str, str]:
    """The MCP request metadata headers; ``Mcp-Name`` only names a tool call."""
    headers = {
        "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
        "Mcp-Method": method,
        "Accept": "application/json, text/event-stream",
    }
    if name is not None:
        headers["Mcp-Name"] = name
    return headers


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

    @property
    def base_url(self) -> str:
        """The address a refusal names."""
        return self._base_url

    async def health(self) -> None:
        """Prove the service is reachable AND answers JSON, or raise the refusal.

        It is the same door the relay uses, so an interstitial answering 200 is an
        unhealthy service, not a surprise on the first call.
        """
        await self._send("GET /health", partial(self._client.get, "/health"))

    async def _send(self, label: str, send: Callable[[], Awaitable[httpx.Response]]) -> dict[str, JsonValue]:
        """One request, one refusal shape: a transport error, a non-200 answer, and a
        200 body that is not a JSON object alike -- a status alone is never trusted."""
        try:
            response = await send()
        except httpx.HTTPError as error:
            raise ServiceRefusal(self._base_url, str(error)) from error
        if response.status_code != httpx.codes.OK:
            raise ServiceRefusal(self._base_url, f"{label} answered {response.status_code}")
        return self._answer(label, response)

    def _answer(self, label: str, response: httpx.Response) -> dict[str, JsonValue]:
        """Decode the one 200 answer; an interstitial, an empty body or an SSE stream is
        the same typed refusal, so one bad answer cannot kill the relay (#1543). The wire's
        own decoder, as the SDK's ``json_body`` uses it, keeps a huge result relayed.
        """
        try:
            payload = response.json()
        except ValueError as error:
            raise ServiceRefusal(self._base_url, f"{label} answered a non-JSON body") from error
        if not isinstance(payload, dict):
            raise ServiceRefusal(self._base_url, f"{label} answered no result: not a JSON object")
        return payload

    async def call_tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """Invoke one declared tool; return the service's own ``tools/call`` result.

        Nothing is re-shaped here: the result object the service answers with IS
        the contract, so the relay cannot drift from the service's own wire shape.
        """
        params: dict[str, JsonValue] = {"name": name, "arguments": arguments, "_meta": _meta()}
        return await self._mcp(_METHOD_TOOLS_CALL, params, name=name)

    async def discover(self) -> dict[str, JsonValue]:
        """The service's own ``server/discover`` answer: its versions and capabilities."""
        return await self._mcp(_METHOD_DISCOVER, {"_meta": _meta()})

    async def list_tools(self) -> dict[str, JsonValue]:
        """The service's own ``tools/list`` answer: the roster this relay can reach."""
        return await self._mcp(_METHOD_TOOLS_LIST, {"_meta": _meta()})

    async def _mcp(
        self, method: str, params: dict[str, JsonValue], *, name: str | None = None
    ) -> dict[str, JsonValue]:
        """One JSON-RPC request over ``POST /mcp``: the result object, or the refusal."""
        body = {"jsonrpc": "2.0", "id": _REQUEST_ID, "method": method, "params": params}
        post = partial(self._client.post, "/mcp", json=body, headers=_headers(method, name))
        payload = await self._send(f"POST /mcp {method}", post)
        result = payload.get("result")
        if not isinstance(result, dict):
            raise ServiceRefusal(self._base_url, f"{method} answered no result: {payload.get('error')}")
        return result
