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
from crawlutron_sdk.wire import Endpoint

__all__ = ["HttpServiceTransport"]

#: The app's identity on the wire; the version is the installed wheel's, never a literal.
_CLIENT_NAME = "crawlutron-mcp"
_CLIENT_VERSION = importlib.metadata.version(_CLIENT_NAME)

#: A stateless relay sends one request per body; the id is its own and echoed back.
_REQUEST_ID = 1

#: The three methods the stateless endpoint serves; the relay speaks all of them.
_METHOD_DISCOVER = "server/discover"
_METHOD_TOOLS_LIST = "tools/list"
_METHOD_TOOLS_CALL = "tools/call"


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


def _retry_after(response: httpx.Response) -> int | str | None:
    """The ``Retry-After`` window as delta-seconds, or its raw header text."""
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return raw


class HttpServiceTransport:
    """``ServiceTransport`` over HTTP: one ``tools/call`` per invocation."""

    def __init__(self, endpoint: Endpoint) -> None:
        self._endpoint = endpoint
        self._client = endpoint.async_client()

    async def aclose(self) -> None:
        """Release the wire client, so a short-lived relay does not leak connections."""
        await self._client.aclose()

    @property
    def base_url(self) -> str:
        """The address a refusal names."""
        return self._endpoint.base_url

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
            raise ServiceRefusal(self._endpoint.base_url, str(error)) from error
        if response.status_code != httpx.codes.OK:
            raise self._refusal(label, response)
        return self._answer(label, response)

    def _refusal(self, label: str, response: httpx.Response) -> ServiceRefusal:
        """Decode a non-200 body through ``_answer`` so a service error keeps its verdict."""
        status = response.status_code
        try:
            payload = self._answer(label, response)
        except ServiceRefusal:
            payload = None
        if payload is not None:
            error = payload.get("error")
            if isinstance(error, dict):
                rpc_code = error.get("code")
                message = error.get("message")
                if isinstance(rpc_code, int) and not isinstance(rpc_code, bool) and isinstance(message, str):
                    data = error.get("data")
                    machine = data.get("code") if isinstance(data, dict) else None
                    return ServiceRefusal(
                        self._endpoint.base_url,
                        f"{label} answered {status}",
                        status=status,
                        rpc_code=rpc_code,
                        code=machine if isinstance(machine, str) else None,
                        message=message,
                        data=data,
                        retry_after=_retry_after(response),
                    )
        return ServiceRefusal(self._endpoint.base_url, f"{label} answered {status}")

    def _answer(self, label: str, response: httpx.Response) -> dict[str, JsonValue]:
        """Decode the one 200 answer; an interstitial, an empty body or an SSE stream is
        the same typed refusal, so one bad answer cannot kill the relay (#1543). The wire's
        own decoder, as the SDK's ``json_body`` uses it, keeps a huge result relayed.
        """
        try:
            payload = response.json()
        except (ValueError, RecursionError) as error:
            raise ServiceRefusal(self._endpoint.base_url, f"{label} answered a non-JSON body") from error
        if not isinstance(payload, dict):
            raise ServiceRefusal(self._endpoint.base_url, f"{label} answered no result: not a JSON object")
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
            raise ServiceRefusal(
                self._endpoint.base_url, f"{method} answered no result: {payload.get('error')}"
            )
        return result
