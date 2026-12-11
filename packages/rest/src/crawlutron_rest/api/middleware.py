"""ASGI middleware: body-size cap and the DNS-rebinding Origin guard.

``limit_request_body`` caps bodies at ``receive()`` and refuses a truncated
declared body (#619); ``reject_hostile_origin`` refuses a hostile browser Origin.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.responses import Response
from starlette.types import Message, Receive

from crawlutron_mcp.constants import INVALID_REQUEST
from crawlutron_mcp.protocol import error_response
from crawlutron_rest.api.exceptions import error_envelope
from safe_url.address_class import is_loopback_bind

MAX_REQUEST_BODY_BYTES = 16 * 1024 * 1024

# Per-read idle window: bounds one wait, so a stalled client is refused quickly.
BODY_DEADLINE_SECONDS = 30.0

# Aggregate budget for one body arm: progress alone never pins the middleware.
BODY_TOTAL_DEADLINE_SECONDS = 300.0

# Bodies above this window stream through a counter; small ones are buffered.
# The bound is fixed, so middleware memory stays O(1) per request.
_BUFFER_WINDOW = 8192


class _BodyFramingError(Exception):
    """A declared body ended early or was malformed; the 413 path owns the refusal."""


class _ClientStall(Exception):
    """The client stopped delivering inside the idle window; the stall refusal owns it."""


class _BodyBudgetExhausted(Exception):
    """The aggregate body budget ran out while the client was still delivering."""


def _disconnect() -> Message:
    """The message a read gets once the request body has ended.

    ASGI's post-body answer is a disconnect (Starlette's ``_CachedRequest`` refuses
    any further ``http.request``), and it is what a real server eventually sends.
    """
    return {"type": "http.disconnect"}


def _carries(error: BaseException, kind: type[Exception]) -> bool:
    """True for ``kind`` itself, or the anyio task group wrapping it.

    Starlette's BaseHTTPMiddleware reads the inner app's receive inside a task
    group, so a receive failure reaches the body middleware as an ExceptionGroup.
    """
    if isinstance(error, kind):
        return True
    return isinstance(error, BaseExceptionGroup) and error.subgroup(kind) is not None


async def _own_framing_refusal(call_next, request, max_bytes: int) -> Response:
    """Run the app, answering a named refusal for a body failure instead of leaking it.

    A stall is answered as a stall, the aggregate as its own deadline refusal, and
    only a framing failure as the byte cap; app time is never converted.
    """
    try:
        return await call_next(request)
    except Exception as error:
        if _carries(error, _ClientStall):
            return _error_stall()
        if _carries(error, _BodyBudgetExhausted):
            return _error_deadline()
        if not _carries(error, _BodyFramingError):
            raise
        return _error_413(max_bytes)


def _make_deadline_receive(
    original_receive: Receive,
    *,
    deadline: float,
    clock: Callable[[], float] | None = None,
) -> Receive:
    """One aggregate budget per request, app time included, then an idle window per read.

    ``deadline`` is pinned on ``clock`` once by ``limit_request_body`` and shared by
    every arm; ``clock`` is a value seam only.
    """
    terminated = False
    read_clock = clock or time.monotonic

    async def receive() -> Message:
        nonlocal terminated
        if terminated:
            return _disconnect()
        remaining = deadline - read_clock()
        window = min(BODY_DEADLINE_SECONDS, remaining)
        try:
            message = await asyncio.wait_for(original_receive(), window)
        except TimeoutError as error:
            if window == remaining:
                raise _BodyBudgetExhausted from error
            raise _ClientStall from error
        if message.get("type") == "http.request" and not message.get("more_body", False):
            terminated = True
        return message

    return receive


def origin_allowed(origin: str | None) -> bool:
    """Judge a browser Origin for the DNS-rebinding defense.

    Absent Origin is tooling; a present one must be an http(s) loopback origin.
    """
    if not origin:
        return True
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    return is_loopback_bind(parts.hostname or "")


async def reject_hostile_origin(request: Request, call_next):
    """Reject a present, non-loopback browser Origin (DNS-rebinding defense).

    Only a present but disallowed Origin is a 403; the shape follows the surface:
    /mcp answers with the JSON-RPC error object, every REST route the envelope.
    """
    origin = request.headers.get("origin")
    if not origin_allowed(origin):
        if request.url.path.startswith("/mcp"):
            return JSONResponse(
                status_code=403,
                content=error_response(None, INVALID_REQUEST, "Origin not allowed"),
            )
        return JSONResponse(
            status_code=403,
            # The Origin header is attacker-controlled: the envelope names the
            # refusal, never echoing the caller's text back (#655).
            content=error_envelope("origin_not_allowed", "Origin not allowed"),
        )
    return await call_next(request)


async def _drain_declared_body(
    original_receive: Receive,
    *,
    max_bytes: int,
    deadline: float,
    clock: Callable[[], float] | None = None,
) -> None:
    """Discard a refused declared body up to ``max_bytes`` -- never unbounded.

    Past the cap the client is streaming forever or lying; the 413's
    Connection: close aborts the remainder. The idle window bounds slow-post holds.
    """
    drained = 0
    deadline_receive = _make_deadline_receive(original_receive, deadline=deadline, clock=clock)
    while drained < max_bytes:
        try:
            message = await deadline_receive()
        except (_ClientStall, _BodyBudgetExhausted):
            return
        if not message.get("more_body", False):
            break
        drained += len(message.get("body", b"") or b"")


def _error_413(max_bytes: int) -> JSONResponse:
    """The one 413 the middleware answers, oversized or truncated alike."""
    return JSONResponse(
        status_code=413,
        content=error_envelope(
            "request_too_large",
            "Request body exceeds the maximum allowed size",
            {"max_bytes": max_bytes},
        ),
        headers={"Connection": "close"},
    )


def _error_stall() -> JSONResponse:
    """The stall refusal: the client stopped delivering, never the byte cap."""
    return JSONResponse(
        status_code=408,
        content=error_envelope("request_timeout", "Request body stalled before completion"),
        headers={"Connection": "close"},
    )


def _error_deadline() -> JSONResponse:
    """The aggregate refusal: the body never completed inside its total budget."""
    return JSONResponse(
        status_code=413,
        content=error_envelope("request_body_deadline", "Request body did not complete within its deadline"),
        headers={"Connection": "close"},
    )


async def _collect_declared_body(
    original_receive: Receive,
    *,
    declared: int,
    overflow: list[bool],
    deadline: float,
    clock: Callable[[], float] | None = None,
) -> list[Message] | None:
    """Verify a declared length arrives, buffering at most those bytes (#921).

    A crossing chunk is split so nothing past the declaration is buffered; a body
    ending at the declaration with more streaming flows capped-through (#666)."""
    buffered: list[Message] = []
    received = 0
    deadline_receive = _make_deadline_receive(original_receive, deadline=deadline, clock=clock)
    while received < declared:
        message = await deadline_receive()
        if message.get("type") != "http.request":
            # A non-request message mid-collect is a disconnect (uvicorn
            # re-delivers it forever): the body is truncated (#619), not spinnable.
            return None
        body = message.get("body", b"") or b""
        excess = (received + len(body)) - declared
        if excess > 0:
            keep = len(body) - excess
            buffered.append({**message, "body": body[:keep], "more_body": False})
            overflow[0] = True
            overflow[1] = bool(message.get("more_body", False))
            return buffered
        buffered.append(message)
        received += len(body)
        if received >= declared:
            return buffered
        if not message.get("more_body", False):
            return None
    return buffered


def _replaying_receive(buffered: list[Message], capped: Receive) -> Receive:
    """Serve the buffered declared body, then the capped pass-through (#666).

    A body that ended at its declaration hands the app a disconnect; a split body
    already ended in the buffer, so neither re-enters the capped stream.
    """
    replay = iter(buffered)
    ended = (
        bool(buffered)
        and buffered[-1].get("type") == "http.request"
        and not buffered[-1].get("more_body", False)
    )

    async def receive() -> Message:
        for message in replay:
            return message
        if ended:
            return _disconnect()
        return await capped()

    return receive


def _capped_receive_for(
    original_receive: Receive,
    *,
    max_bytes: int,
    truncated: list[bool],
    deadline: float,
    clock: Callable[[], float] | None = None,
):
    """The sticky cap for undeclared bodies: once truncating, every later
    receive hands the app nothing while the socket still drains."""
    bytes_delivered = 0
    deadline_receive = _make_deadline_receive(original_receive, deadline=deadline, clock=clock)

    async def receive() -> Message:
        nonlocal bytes_delivered, truncated
        message = await deadline_receive()
        if message.get("type") != "http.request":
            return message
        # The truncating chunk is not charged to bytes_delivered, so a later
        # receive must not read a positive budget from it and admit more.
        if truncated[0]:
            return {**message, "body": b"", "more_body": False}
        body = message.get("body", b"") or b""
        if not body:
            return message
        remaining = max_bytes - bytes_delivered
        if remaining <= 0:
            truncated[0] = True
            return {**message, "body": b"", "more_body": False}
        if len(body) > remaining:
            truncated[0] = True
            return {**message, "body": body[:remaining], "more_body": False}
        bytes_delivered += len(body)
        return message

    return receive


def _declared_stream_receive(
    original_receive: Receive,
    *,
    declared: int,
    max_bytes: int,
    overflow: list[bool],
    truncating: list[bool],
    deadline: float,
    clock: Callable[[], float] | None = None,
) -> Receive:
    """Count a declared body through to the app without retaining it."""
    delivered = 0
    capped: Receive | None = None
    deadline_receive = _make_deadline_receive(original_receive, deadline=deadline, clock=clock)

    async def receive() -> Message:
        nonlocal delivered, capped
        if capped is not None:
            # Post-declaration flow-through: never read a message here, or the
            # client's terminating empty chunk is swallowed and the next read stalls.
            return await capped()
        message = await deadline_receive()
        if message.get("type") != "http.request":
            if delivered >= declared:
                return message
            raise _BodyFramingError
        body = message.get("body", b"") or b""
        room = declared - delivered
        if len(body) > room:
            keep = body[:room] if room > 0 else b""
            overflow[0] = True
            overflow[1] = bool(message.get("more_body", False))
            delivered = declared
            return {**message, "body": keep, "more_body": False}
        delivered += len(body)
        if not message.get("more_body", False) and delivered < declared:
            raise _BodyFramingError
        if delivered == declared and message.get("more_body", False):
            capped = _capped_receive_for(
                original_receive,
                max_bytes=max_bytes - declared,
                truncated=truncating,
                deadline=deadline,
                clock=clock,
            )
        return message

    return receive


async def _declared_length(
    request: Request, *, max_bytes: int, deadline: float, clock: Callable[[], float] | None = None
) -> int | None:
    """Validate the framing header; None means the caller must answer 413."""
    receive = request.receive
    values = {
        value.decode("latin-1")
        for name, value in request.scope.get("headers", [])
        if name == b"content-length"
    }
    if len(values) > 1:
        # Distinct values are a framing contradiction: drain, never pick one.
        await _drain_declared_body(receive, max_bytes=max_bytes, deadline=deadline, clock=clock)
        return None
    raw = request.headers.get("content-length")
    if raw is None:
        return 0
    try:
        declared = int(raw)
    except ValueError:
        return None
    if not raw.isascii() or not raw.isdigit() or declared > max_bytes:
        # Mirror truncation: drain the refused body before the 413.
        await _drain_declared_body(receive, max_bytes=max_bytes, deadline=deadline, clock=clock)
        return None
    return declared


async def _serve_declared_body(
    request,
    call_next,
    original_receive,
    *,
    declared: int,
    max_bytes: int,
    deadline: float,
    clock: Callable[[], float] | None = None,
):
    """Run one declared body through the bounded-window or streaming path."""
    overflow: list[bool] = [False, False]
    truncating: list[bool] = [False]
    if declared > _BUFFER_WINDOW:
        request._receive = _declared_stream_receive(
            original_receive,
            declared=declared,
            max_bytes=max_bytes,
            overflow=overflow,
            truncating=truncating,
            deadline=deadline,
            clock=clock,
        )
    else:
        try:
            buffered = await _collect_declared_body(
                original_receive, declared=declared, overflow=overflow, deadline=deadline, clock=clock
            )
        except _ClientStall:
            return _error_stall()
        except _BodyBudgetExhausted:
            return _error_deadline()
        if buffered is None:
            return _error_413(max_bytes)
        request._receive = _replaying_receive(
            buffered,
            _capped_receive_for(
                original_receive,
                max_bytes=max_bytes - declared,
                truncated=truncating,
                deadline=deadline,
                clock=clock,
            ),
        )
    response = await _own_framing_refusal(call_next, request, max_bytes)
    if overflow[0] or truncating[0]:
        # Close on any split/truncation so keep-alive cannot reuse the stream (#921).
        if overflow[1]:
            await _drain_declared_body(original_receive, max_bytes=max_bytes, deadline=deadline, clock=clock)
        response.headers["Connection"] = "close"
    return response


async def limit_request_body(
    request: Request,
    call_next,
    *,
    max_bytes: int = MAX_REQUEST_BODY_BYTES,
    clock: Callable[[], float] | None = None,
):
    """Cap declared request bodies; overflow is split, never routed (#921). #619
    truncation and #675 malformed length both refuse 413 like an oversize body.
    ``clock`` seams both the idle window and the aggregate; production passes nothing."""
    original_receive = request.receive
    deadline = (clock or time.monotonic)() + BODY_TOTAL_DEADLINE_SECONDS
    declared = await _declared_length(request, max_bytes=max_bytes, deadline=deadline, clock=clock)
    if declared is None:
        return _error_413(max_bytes)
    if declared:
        return await _serve_declared_body(
            request,
            call_next,
            original_receive,
            declared=declared,
            max_bytes=max_bytes,
            deadline=deadline,
            clock=clock,
        )
    truncating: list[bool] = [False]
    request._receive = _capped_receive_for(
        original_receive, max_bytes=max_bytes, truncated=truncating, deadline=deadline, clock=clock
    )
    response = await _own_framing_refusal(call_next, request, max_bytes)
    if truncating[0]:
        response.headers["Connection"] = "close"
    return response


__all__ = [
    "BODY_DEADLINE_SECONDS",
    "BODY_TOTAL_DEADLINE_SECONDS",
    "MAX_REQUEST_BODY_BYTES",
    "limit_request_body",
    "origin_allowed",
    "reject_hostile_origin",
]
