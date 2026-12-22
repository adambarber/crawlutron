"""MCP 2026-07-28 dispatch: the initialize/ping handshake, then discover, list and call.

One implementation serves both doors: the stdio app and the HTTP endpoint.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import NoReturn, cast

from pydantic import BaseModel, ValidationError

from crawlutron.models.json_value import JsonValue
from crawlutron.runtime.logging_config import TRACEBACK, redact_traceback
from crawlutron.service.error_rendering import MachineCode, redact_urls_in_text
from crawlutron.service.errors import ValidationRefusal
from crawlutron.service.field_hints import error_hint_for
from crawlutron_mcp.constants import (
    CACHE_SCOPE,
    DEFAULT_TTL_MS,
    DISCOVER_TTL_MS,
    HEADER_MISMATCH,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    META_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    SUPPORTED_PROTOCOL_VERSIONS,
    UNSUPPORTED_PROTOCOL_VERSION,
)
from crawlutron_mcp.protocol import (
    ProtocolValidationError,
    decode_header_value,
    error_response,
    object_params,
    ping_response,
    result_response,
    server_info,
    tool_arguments,
    validate_meta,
)
from crawlutron_mcp.tool_results import bounded_echo, validation_message

logger = logging.getLogger(__name__)


def _tool_roster() -> str:
    """Every served tool by name, derived from the registry so the text cannot go stale."""
    from crawlutron_mcp.registry import TOOL_SPECS

    return ", ".join(spec.name for spec in TOOL_SPECS)


def _instructions() -> str:
    """The usage guidance the handshake and the discovery answer both carry."""
    return (
        f"Policy-driven web crawler. Tools: {_tool_roster()}. search discovers public URLs "
        "from a query (results are not crawled); crawl fetches one or more URLs per the "
        "/v1/crawl policy; map walks a root's URL frontier; render drives the browser; "
        "read_crawl_result / read_crawl_trace read a stored crawl response or its trace "
        "(poll read_crawl_result while a crawl runs); admit checks one URL pre-flight; "
        "crawl_and_extract returns extracted content; policy_suggestions proposes host "
        "policy rules from recorded evidence; the job tools manage whole-site crawl jobs "
        "over /v1/jobs; the watch tools are poll-only URL revalidation watches over "
        "/v1/watches. Search result titles and snippets are provider-supplied and "
        "unverified until crawled. The service classifies blocked/challenge outcomes but "
        "does not bypass CAPTCHAs, WAFs, login, or paywalls."
    )


def _capabilities() -> dict[str, JsonValue]:
    """The one capability set this server advertises: tools, and nothing else."""
    return {"tools": {}}


def _negotiated_version(params: dict[str, JsonValue]) -> str:
    """The client's version when we speak it, else our latest: no silent echo."""
    requested = params.get("protocolVersion")
    if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return SUPPORTED_PROTOCOL_VERSIONS[-1]


def initialize_result(params: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """The session's first answer: negotiated version, capabilities, server identity."""
    return {
        "protocolVersion": _negotiated_version(params),
        "capabilities": _capabilities(),
        "serverInfo": server_info(),
        "instructions": _instructions(),
    }


#: The methods that open a session and therefore precede the _meta ceremony. One set
#: serves both the transport exemption and the dispatch roster, so the two cannot drift.
HANDSHAKE_METHODS: frozenset[str] = frozenset({"initialize"})


def sync_method_result(
    method: str, params: dict[str, JsonValue], *, request_id: int | str = 0
) -> dict[str, JsonValue] | None:
    """The result for every method but the async ``tools/call``; None names no method.

    One roster serves both doors, so a method added here cannot answer on one and
    404 on the other.
    """
    if isinstance(method, str) and method in HANDSHAKE_METHODS:
        return initialize_result(params)
    if method == "ping":
        return ping_response()
    if method == "server/discover":
        return discover_result()
    if method == "tools/list":
        _refuse_a_cursor(params, request_id)
        return tools_list_result()
    return None


def _refuse_a_cursor(params: dict[str, JsonValue], request_id: int | str) -> None:
    """Refuse a list cursor: every tool list fits one page, so no token was ever issued.

    Silently ignoring the token would answer the same page whatever the client asked for,
    which is what a client takes as a valid continuation (#2238).
    """
    cursor = params.get("cursor")
    if cursor is None:
        return
    raise ProtocolValidationError(
        400,
        error_response(
            request_id,
            INVALID_PARAMS,
            "Unknown cursor: the whole tool list is on one page, so no continuation was issued",
        ),
    )


def discover_result() -> dict[str, JsonValue]:
    return {
        "resultType": "complete",
        "supportedVersions": list(SUPPORTED_PROTOCOL_VERSIONS),
        "capabilities": _capabilities(),
        "instructions": _instructions(),
        "ttlMs": DISCOVER_TTL_MS,
        "cacheScope": CACHE_SCOPE,
    }


def tools_list_result() -> dict[str, JsonValue]:
    from crawlutron_mcp.registry import TOOL_SPECS

    tools: list[dict[str, JsonValue]] = []
    for spec in TOOL_SPECS:
        definition: dict[str, JsonValue] = {
            "name": spec.name,
            "title": spec.title,
            "description": spec.description,
            "inputSchema": spec.input_schema,
        }
        if spec.output_schema is not None:
            definition["outputSchema"] = spec.output_schema
        tools.append(definition)
    return {
        "resultType": "complete",
        "tools": cast(JsonValue, tools),
        "ttlMs": DEFAULT_TTL_MS,
        "cacheScope": CACHE_SCOPE,
    }


def _validate_transport(
    request_id: int | str,
    method: JsonValue,
    params: dict[str, JsonValue],
    protocol_version_header: str | None,
    method_header: str | None,
    name_header: str | None,
) -> None:
    """Validate request metadata headers against the body.

    A missing protocol-version header is -32020 and an unsupported one -32022, both before
    ``_meta`` is read, so a legacy client (no ``_meta``, no header) is told the version.
    """
    if isinstance(method, str) and method in HANDSHAKE_METHODS:
        if method_header is not None and method_header != method:
            _raise_method_mismatch(request_id)
        return
    _validate_protocol_version(request_id, protocol_version_header)
    validate_meta(params, request_id)
    _validate_meta_matches_header(request_id, params, protocol_version_header)
    _validate_method_header(request_id, method, method_header)
    if method == "tools/call":
        _validate_name_header(request_id, params, name_header)


def _protocol_error(
    request_id: int | str, code: int, message: str, data: JsonValue | None = None
) -> ProtocolValidationError:
    """One constructor for the 400 envelope every header check raises."""
    return ProtocolValidationError(400, error_response(request_id, code, message, data=data))


def _validate_protocol_version(request_id: int | str, header: str | None) -> None:
    """The header must exist and name a supported protocol version."""
    if header is None:
        raise _protocol_error(request_id, HEADER_MISMATCH, "Missing required header: MCP-Protocol-Version")
    if header not in SUPPORTED_PROTOCOL_VERSIONS:
        raise _protocol_error(
            request_id,
            UNSUPPORTED_PROTOCOL_VERSION,
            "Unsupported protocol version",
            data={
                "supported": list(SUPPORTED_PROTOCOL_VERSIONS),
                "requested": bounded_echo(header),
            },
        )


def _validate_meta_matches_header(
    request_id: int | str, params: dict[str, JsonValue], header: str | None
) -> None:
    """The body's _meta protocol version must agree with the header."""
    meta = params.get("_meta")
    meta_version = (meta if isinstance(meta, dict) else {}).get(META_PROTOCOL_VERSION)
    if meta_version != header:
        raise _protocol_error(
            request_id,
            HEADER_MISMATCH,
            "MCP-Protocol-Version header does not match _meta",
            data={"code": MachineCode.HEADER_MISMATCH.value},
        )


def _raise_method_mismatch(request_id: int | str) -> NoReturn:
    """The one refusal for a ``Mcp-Method`` header naming another method."""
    raise _protocol_error(
        request_id,
        HEADER_MISMATCH,
        "Mcp-Method header does not match the request method",
        data={"code": MachineCode.HEADER_MISMATCH.value},
    )


def _validate_method_header(request_id: int | str, method: JsonValue, header: str | None) -> None:
    """The Mcp-Method header must exist and name the body's method."""
    if header is None:
        raise _protocol_error(request_id, HEADER_MISMATCH, "Missing required header: Mcp-Method")
    if header != method:
        _raise_method_mismatch(request_id)


def _validate_name_header(request_id: int | str, params: dict[str, JsonValue], header: str | None) -> None:
    """On tools/call the Mcp-Name header must decode to the body's tool name."""
    tool_name = params.get("name")
    if header is None:
        raise _protocol_error(request_id, HEADER_MISMATCH, "Missing required header: Mcp-Name")
    if decode_header_value(header) != tool_name:
        raise _protocol_error(
            request_id,
            HEADER_MISMATCH,
            "Mcp-Name header does not match the tool name",
            data={"code": MachineCode.HEADER_MISMATCH.value},
        )


def _unknown_tool(request_id: int | str) -> dict[str, JsonValue]:
    """A stable refusal: the caller-supplied name is never echoed."""
    return error_response(
        request_id, INVALID_PARAMS, "Unknown tool", data={"code": MachineCode.UNKNOWN_TOOL.value}
    )


def _unknown_method(request_id: int | str) -> dict[str, JsonValue]:
    """A stable refusal: the caller-supplied method is never echoed."""
    return error_response(
        request_id, METHOD_NOT_FOUND, "Method not found", data={"code": MachineCode.UNKNOWN_METHOD.value}
    )


def _refusal_for_validation_error(
    error: ValidationError, request_model: type[BaseModel]
) -> ValidationRefusal:
    """Build one tool-error refusal for a pydantic validation error, carrying the
    nearest-accepted-field remedy derived by the shared typed core owner."""
    entries: list[dict[str, object]] = []
    hint_texts: list[str] = []
    for err in error.errors():
        entry: dict[str, object] = {"msg": err.get("msg")}
        hint_entry = error_hint_for(cast("Mapping[str, object]", err), request_model)
        if hint_entry.hint is not None:
            entry["hint"] = hint_entry.hint
            hint_texts.append(f"did you mean {hint_entry.hint!r}?")
        if hint_entry.accepted is not None:
            entry["accepted"] = list(hint_entry.accepted)
        entries.append(entry)
    message = validation_message(error)
    if hint_texts:
        message = f"{message}; " + " ".join(hint_texts)
    return ValidationRefusal("validation_error", message, {"errors": cast("list[JsonValue]", entries)})


async def call_tool(
    request_id: int | str,
    body: dict[str, JsonValue],
    settings,
    shutdown_event,
    container=None,
    **door,
) -> JsonValue:
    """Invoke one declared tool; the door environment forwards to dispatch."""
    from crawlutron_mcp.handlers import dispatch
    from crawlutron_mcp.registry import TOOLS_BY_NAME
    from crawlutron_mcp.tool_results import tool_error_result

    params = body

    name = params.get("name")
    if not isinstance(name, str):
        return _unknown_tool(request_id)
    spec = TOOLS_BY_NAME.get(name)
    if spec is None:
        return _unknown_tool(request_id)
    # ``arguments`` is optional in the spec: an omitted or null member is the empty object.
    arguments = tool_arguments(params)
    if arguments is None:
        return error_response(request_id, INVALID_PARAMS, "Tool arguments must be an object")
    try:
        payload = spec.request_model(**arguments)
    except ValidationError as error:
        # Every tool is admitted through its request model; a pydantic error is a tool error.
        result = tool_error_result(_refusal_for_validation_error(error, spec.request_model))
    except ValueError as error:
        # A non-pydantic ValueError carries no model context: no remedy, no hint.
        result = tool_error_result(ValidationRefusal("validation_error", validation_message(error)))
    else:
        result = await dispatch(
            spec, payload, settings=settings, shutdown_event=shutdown_event, container=container, **door
        )
    success: dict[str, JsonValue] = {
        "resultType": "complete",
        "content": [{"type": "text", "text": result.text}],
        "isError": result.is_error,
    }  # A client validates structuredContent against the tool's outputSchema, which describes
    # the success shape: beside ``isError`` it would contradict the error it names, so the
    # object itself decides what it may publish.
    published = result.wire_structured()
    if published is not None:
        success["structuredContent"] = published
    return result_response(request_id, success)


def _envelope_rejection(body: dict[str, JsonValue]) -> tuple[int, JsonValue] | None:
    """Return the Invalid Request rejection for a malformed JSON-RPC envelope.
    A wrong/absent ``jsonrpc`` version or a boolean/non-str-or-int ``id`` is
    refused here, before the request is dispatched.
    """
    if body.get("jsonrpc") != "2.0":
        return 400, error_response(None, INVALID_REQUEST, "Invalid JSON-RPC request")
    if "id" in body:
        request_id = body.get("id")
        if isinstance(request_id, bool) or not isinstance(request_id, (int, str)):
            return 400, error_response(None, INVALID_REQUEST, "Request id must be an integer or string")
    return None


async def _dispatch_method(
    request_id: int | str,
    method: object,
    params: dict[str, JsonValue],
    settings,
    shutdown_event,
    container=None,
    **door,
) -> tuple[int, JsonValue | None]:
    """Route one validated method; an unknown method is a 404."""
    if method == "tools/call":
        return 200, await call_tool(request_id, params, settings, shutdown_event, container=container, **door)
    result = sync_method_result(method, params, request_id=request_id) if isinstance(method, str) else None
    if result is None:
        return 404, _unknown_method(request_id)
    return 200, result_response(request_id, result)


def _log_request_failure(method: JsonValue, request_id: int | str, exc: Exception) -> None:
    """Log one redacted record, traceback included, for an unhandled request exception."""
    logger.error(
        "mcp_request_failed",
        extra={
            "method": redact_urls_in_text(str(method)),
            "request_id": redact_urls_in_text(str(request_id)),
            "error_detail": redact_urls_in_text(str(exc)),
            TRACEBACK: redact_traceback(exc),
        },
    )


async def handle_mcp_request(
    body: dict[str, JsonValue],
    *,
    protocol_version_header: str | None,
    method_header: str | None,
    name_header: str | None,
    settings,
    shutdown_event,
    concurrency_tracker=None,
    job_store=None,
    watch_store=None,
    result_store=None,
    caller=None,
    caller_auth=None,
    container=None,
) -> tuple[int, JsonValue | None]:
    """Process one JSON-RPC message; returns ``(http_status, payload_or_None)``.

    A ``None`` payload means the request was accepted as a notification (202).
    """
    rejection = _envelope_rejection(body)
    if rejection is not None:
        return rejection
    if "id" not in body:
        # This revision defines no client-sent notifications over streamable
        # HTTP that the server must act on; accept and drain.
        return 202, None
    request_id = cast(int | str, body.get("id"))
    method = body.get("method")
    params = object_params(body)
    if params is None:
        return 400, error_response(request_id, INVALID_PARAMS, "Params must be an object")
    try:
        _validate_transport(
            request_id,
            method,
            params,
            protocol_version_header,
            method_header,
            name_header,
        )
        return await _dispatch_method(
            request_id,
            method,
            params,
            settings,
            shutdown_event,
            container=container,
            concurrency_tracker=concurrency_tracker,
            job_store=job_store,
            watch_store=watch_store,
            result_store=result_store,
            caller=caller,
            caller_auth=caller_auth,
        )
    except ProtocolValidationError as error:
        return error.status_code, error.payload
    except Exception as exc:
        _log_request_failure(method, request_id, exc)
        return 500, error_response(request_id, INTERNAL_ERROR, "Internal error")


__all__ = [
    "HANDSHAKE_METHODS",
    "discover_result",
    "handle_mcp_request",
    "initialize_result",
    "sync_method_result",
    "tools_list_result",
]
