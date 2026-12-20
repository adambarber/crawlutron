"""The app's stdio MCP loop: the library answers the handshake, discover and list.

The tool contract is byte-identical because neither side re-shapes it: ``tools/call``
is the service's own result object, relayed untouched.
"""

from __future__ import annotations

import sys
from typing import cast

from crawlutron.models.json_value import JsonValue
from crawlutron.safety.json_safe import EmissionRefused, ParseRefused, dump_json, parse_json
from crawlutron_mcp.constants import INTERNAL_ERROR, INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND
from crawlutron_mcp.protocol import (
    ProtocolValidationError,
    error_response,
    object_params,
    require_supported_meta,
    result_response,
    tool_arguments,
)
from crawlutron_mcp.registry import TOOLS_BY_NAME
from crawlutron_mcp.server import HANDSHAKE_METHODS, sync_method_result
from crawlutron_mcp.transport import ServiceRefusal, ServiceTransport

__all__ = ["dispatch", "serve"]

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
    params = object_params(body)
    if params is None:
        return error_response(request_id, INVALID_PARAMS, "Params must be an object")
    if isinstance(method, str):
        # The first request of a session precedes the ceremony; every later one carries _meta.
        if method not in HANDSHAKE_METHODS:
            try:
                require_supported_meta(params, request_id)
            except ProtocolValidationError as refusal:
                return _envelope(refusal.payload)
        try:
            local = sync_method_result(method, params, request_id=request_id)
        except ProtocolValidationError as refusal:
            return _envelope(refusal.payload)
        if local is not None:
            return _envelope(result_response(request_id, local))
    if method != "tools/call":
        return error_response(request_id, METHOD_NOT_FOUND, "Method not found")
    name = params.get("name")
    if not isinstance(name, str) or name not in TOOLS_BY_NAME:
        return error_response(request_id, INVALID_PARAMS, "Unknown tool")
    arguments = tool_arguments(params)
    if arguments is None:
        return error_response(request_id, INVALID_PARAMS, "Tool arguments must be an object")
    try:
        result = await transport.call_tool(name, arguments)
    except ServiceRefusal as refusal:
        return _refusal_response(request_id, refusal)
    return _envelope(result_response(request_id, result))


def _refusal_response(request_id: int | str, refusal: ServiceRefusal) -> dict[str, JsonValue]:
    """Re-emit the service's own JSON-RPC error, or the unreachable internal error."""
    if refusal.rpc_code is None:
        return error_response(request_id, INTERNAL_ERROR, str(refusal))
    data: JsonValue = refusal.data
    if refusal.retry_after is not None:
        if isinstance(data, dict):
            data = {**data, "retry_after": refusal.retry_after}
        elif data is None:
            data = {"retry_after": refusal.retry_after}
        else:
            # A scalar data cannot carry an extra key without dropping it; preserve it by name.
            data = {"retry_after": refusal.retry_after, "service_data": data}
    message = refusal.message if refusal.message is not None else str(refusal)
    return error_response(request_id, refusal.rpc_code, message, data=data)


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
        try:
            rendered = dump_json(response)
        except EmissionRefused:
            request_id = cast(int | str | None, response.get("id"))
            rendered = dump_json(error_response(request_id, INTERNAL_ERROR, "Internal error"))
        sys.stdout.write(rendered + "\n")
        sys.stdout.flush()
    return 0
