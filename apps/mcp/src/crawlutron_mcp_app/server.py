"""The app's stdio MCP loop: the library answers discover/list, the service the calls.

The tool contract is byte-identical because neither side re-shapes it: ``tools/call``
is the service's own result object, relayed untouched.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable

from crawlutron.models.json_value import JsonValue
from crawlutron.safety.json_safe import ParseRefused, parse_json
from crawlutron_mcp.constants import INTERNAL_ERROR, INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND
from crawlutron_mcp.protocol import error_response, result_response
from crawlutron_mcp.registry import TOOLS_BY_NAME
from crawlutron_mcp.server import discover_result, tools_list_result
from crawlutron_mcp.transport import ServiceRefusal, ServiceTransport

__all__ = ["dispatch", "serve"]

_METHODS: dict[str, Callable[[], JsonValue]] = {
    "server/discover": discover_result,
    "tools/list": tools_list_result,
}

#: A JSON-RPC request body nests a few levels; the parse door bounds it (#1543).
_MAX_JSON_DEPTH = 32


def _envelope(response: JsonValue) -> dict[str, JsonValue]:
    """The envelope as a JSON object; ``result_response`` always builds one."""
    if not isinstance(response, dict):
        raise TypeError("a JSON-RPC envelope is always an object")
    return response


async def dispatch(body: dict[str, JsonValue], transport: ServiceTransport) -> dict[str, JsonValue] | None:
    """One request in, one JSON-RPC response out; a notification gets no reply."""
    if "id" not in body:
        # JSON-RPC 2.0 §4.1: an id-less body is a notification, never answered.
        # The HTTP door accepts and drains one the same way (202, no payload).
        return None
    request_id = body.get("id")
    if not isinstance(request_id, (int, str)) or isinstance(request_id, bool):
        return error_response(None, INVALID_REQUEST, "Request id must be an integer or string")
    method = body.get("method")
    local = _METHODS.get(method) if isinstance(method, str) else None
    if local is not None:
        return _envelope(result_response(request_id, local()))
    if method != "tools/call":
        return error_response(request_id, METHOD_NOT_FOUND, "Method not found")
    params = body.get("params")
    params = params if isinstance(params, dict) else {}
    name = params.get("name")
    arguments = params.get("arguments")
    # The registry is the library's: an unregistered tool never reaches the service.
    if not isinstance(name, str) or name not in TOOLS_BY_NAME or not isinstance(arguments, dict):
        return error_response(request_id, INVALID_PARAMS, "Unknown tool")
    try:
        result = await transport.call_tool(name, dict(arguments))
    except ServiceRefusal as refusal:
        return error_response(request_id, INTERNAL_ERROR, str(refusal))
    return _envelope(result_response(request_id, result))


def _decode(line: str) -> dict[str, JsonValue] | None:
    """One stdout line as a JSON-RPC body, or None for anything unparseable."""
    try:
        parsed = parse_json(line, expected=dict, max_depth=_MAX_JSON_DEPTH)
    except ParseRefused:
        return None
    return parsed if isinstance(parsed, dict) else None  # a JSON-RPC body is always an object


async def serve(transport: ServiceTransport) -> int:
    """Read newline-delimited JSON-RPC from stdin, write one response line each."""
    for line in sys.stdin:
        stripped = line.strip()
        if not stripped:
            continue
        body = _decode(stripped)
        response: dict[str, JsonValue] | None
        if body is None:
            response = error_response(None, INVALID_REQUEST, "Invalid JSON-RPC request")
        else:
            response = await dispatch(body, transport)
        if response is None:
            continue
        sys.stdout.write(json.dumps(response) + "\n")
        sys.stdout.flush()
    return 0
