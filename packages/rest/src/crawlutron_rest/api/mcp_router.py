"""``POST /mcp`` — MCP 2026-07-28 streamable-HTTP endpoint.

Pure HTTP-wire concern, so it lives in api: parses the JSON-RPC body and
delegates to :func:`crawlutron_mcp.server.handle_mcp_request`.
"""

from __future__ import annotations

import json

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from crawlutron.models.caller_identity import CallerIdentity
from crawlutron.models.error_response import ErrorResponse
from crawlutron.models.json_value import JsonValue
from crawlutron.service.errors import DomainError, KeyVerifyThrottled
from crawlutron_mcp.constants import INVALID_API_KEY, INVALID_REQUEST, PARSE_ERROR, THROTTLED
from crawlutron_mcp.protocol import error_response
from crawlutron_mcp.server import handle_mcp_request
from crawlutron_rest.api.caller_auth import get_caller_identity
from crawlutron_rest.api.dependencies import get_concurrency_tracker, get_settings, get_shutdown_event
from crawlutron_rest.api.route_layer import self_auth_router

router = self_auth_router(tags=["MCP"])


def _refusal_data(machine: str) -> dict[str, JsonValue]:
    """The ``data`` member a protocol-level refusal carries: its machine code."""
    return {"code": machine}


def _invalid_api_key_response() -> JSONResponse:
    """Fixed 401 denial body: no exception-derived text (stack-trace-exposure)."""
    from crawlutron.service.error_rendering import MachineCode

    return JSONResponse(
        status_code=401,
        content=error_response(
            None,
            INVALID_API_KEY,
            "Unknown or revoked API key",
            data=_refusal_data(MachineCode.INVALID_API_KEY.value),
        ),
    )


def _throttled_response(throttled: KeyVerifyThrottled) -> JSONResponse:
    """The key-verify throttle's 429 (#929), never the 401 an invalid key gets."""
    from crawlutron.service.error_rendering import MachineCode

    return JSONResponse(
        status_code=429,
        content=error_response(
            None,
            THROTTLED,
            str(throttled.message),
            data=_refusal_data(MachineCode.THROTTLED.value),
        ),
    )


async def _dispatch(
    request: Request,
    body: dict[str, JsonValue],
    caller: CallerIdentity,
    settings,
    shutdown_event,
) -> tuple[int, JsonValue | None]:
    """Answer one admitted body, refusing loudly when the MCP door is unwired."""
    # An MCP door built without the stash is a wiring defect: refuse 500
    # caller_quota_unwired instead of admitting through the silent singleton default.
    caller_auth = getattr(request.app.state, "caller_quota_admission", None)
    if caller_auth is None:
        raise DomainError(
            500,
            "caller_quota_unwired",
            "the caller-quota admission port is not wired into app.state",
        )
    container = getattr(request.app.state, "effect_container", None)
    loaded = request.app.state.configuration.policy_file
    return await handle_mcp_request(
        body,
        protocol_version_header=request.headers.get("mcp-protocol-version"),
        method_header=request.headers.get("mcp-method"),
        name_header=request.headers.get("mcp-name"),
        settings=settings,
        shutdown_event=shutdown_event,
        container=container,
        concurrency_tracker=get_concurrency_tracker(request),
        job_store=getattr(request.app.state, "job_store", None),
        watch_store=getattr(request.app.state, "watch_store", None),
        result_store=getattr(request.app.state, "result_store", None),
        caller=caller,
        caller_auth=caller_auth,
        policy_file_sha256=None if loaded is None else loaded.sha256,
    )


@router.post(
    "/mcp",
    response_model=None,
    summary="MCP 2026-07-28 streamable HTTP endpoint",
    description=(
        "Stateless Model Context Protocol endpoint (2026-07-28). Every request is an "
        "independent JSON-RPC POST carrying its protocol version and client capabilities "
        "in _meta; the initialize/ping handshake is answered but keeps no session. Every "
        "request except initialize must carry matching MCP-Protocol-Version, Mcp-Method "
        "and (for tools/call) Mcp-Name headers. Call server/discover "
        "to learn supported versions, tools/list for the tool set, and tools/call to invoke "
        "search, crawl, map, or render."
    ),
    responses={
        202: {"description": "Accepted for delivery; the result arrives on the webhook."},
        400: {"model": ErrorResponse, "description": "The body is not a JSON-RPC request."},
        401: {"model": ErrorResponse, "description": "Unknown or revoked API key."},
    },
)
async def mcp_endpoint(
    request: Request,
    settings=Depends(get_settings),
    shutdown_event=Depends(get_shutdown_event),
):
    # The disallowed-Origin gate is the middleware's (one gate, per-surface shape).
    try:
        caller: CallerIdentity = await get_caller_identity(request)
    except KeyVerifyThrottled as throttled:
        return _throttled_response(throttled)
    except (HTTPException, DomainError):
        return _invalid_api_key_response()
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse(
            status_code=400,
            content=error_response(None, PARSE_ERROR, "Parse error"),
        )
    if not isinstance(body, dict):
        return JSONResponse(
            status_code=400,
            content=error_response(None, INVALID_REQUEST, "Invalid Request"),
        )
    status, payload = await _dispatch(request, body, caller, settings, shutdown_event)
    if payload is None:
        return Response(status_code=202)
    return JSONResponse(status_code=status, content=payload)


__all__ = ["router"]
