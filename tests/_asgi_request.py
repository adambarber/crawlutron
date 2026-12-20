"""The one ASGI Request builder the body-cap suites share: every test spelled the
same scope and receive-closure, and the copies drifted (jscpd clone-pairs).
"""

import asyncio
import json
from typing import cast

import httpx
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Message

type _Messages = list[dict[str, object]]


def assert_body_deadline(response: Response) -> None:
    """The 413 envelope every shared-total arm answers: one clamp, one code.

    Seven arrangement sites spelled this triple by hand and drifted into six clone
    clusters (#2302); the verdict is the middleware's, so it is asserted here once.
    """
    assert response.status_code == 413, response.status_code
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_body_deadline", envelope


def assert_deadline_envelope(response: Response, *, status: int, code: str) -> dict[str, object]:
    """One body refusal envelope: status, close header and named code."""
    assert response.status_code == status, response.status_code
    assert response.headers["Connection"] == "close"
    envelope = cast(dict[str, object], json.loads(bytes(response.body)))
    assert envelope["code"] == code, envelope
    return envelope


def assert_stalled_refusal(response: Response) -> dict[str, object]:
    """The stalled-read refusal, named as the stall and never the byte cap."""
    envelope = assert_deadline_envelope(response, status=408, code="request_timeout")
    message = envelope["message"]
    assert isinstance(message, str) and "stall" in message.lower(), envelope
    return envelope


def assert_no_max_bytes_detail(envelope: dict[str, object]) -> None:
    details = envelope.get("details")
    assert details is None or not (isinstance(details, dict) and "max_bytes" in details), envelope


def body_reader_call_next(seen: dict[str, bytes], *, probe: bool = True):
    """A call_next double that reads the whole body into ``seen['body']``;
    ``probe`` (default) also consumes one trailing chunk after ``more_body``
    -- the shape of a streaming reader that checks for a late chunk."""

    async def call_next(req: Request) -> Response:
        body = bytearray()
        while True:
            message = await req.receive()
            body += message.get("body", b"")
            if not message.get("more_body", False):
                break
        if probe:
            extra = await req.receive()
            body += extra.get("body", b"")
        seen["body"] = bytes(body)
        return Response("")

    return call_next


def endpoint_request(
    *,
    method: str = "GET",
    path: str = "/v1/jobs",
    headers: dict[str, str] | None = None,
    remote: str = "10.0.0.9",
) -> Request:
    """A built ASGI HTTP request with a fixed peer, for the anonymous-meter suites."""
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "headers": httpx.Headers(headers or {}).raw,
        "client": (remote, 1234),
        "server": ("test", 80),
        "scheme": "http",
        "query_string": b"",
        "root_path": "",
    }
    return Request(scope)


def arm_total_deadline(monkeypatch, seconds: float = 250.0) -> None:
    """Pin the middleware's aggregate body deadline through the injected clock."""
    import crawlutron_rest.api.middleware as mw

    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", seconds)


def make_request(
    messages: _Messages, headers: list[tuple[bytes, bytes]] | None = None, *, receive=None
) -> Request:
    """A Request whose receive() pops the scripted ASGI message list, or a
    caller-supplied receive double for the slow-client suites."""

    if receive is None:

        async def receive() -> Message:
            return messages.pop(0)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": headers or [],
        "query_string": b"",
    }
    return Request(scope, receive=receive)


def two_chunk_request(headers: list[tuple[bytes, bytes]], body: bytes = b"Z" * 40) -> Request:
    """A request carrying one body chunk plus the terminator message -- the
    arrange the declared-body refusal suites share (drainable, not empty)."""
    return make_request(
        [
            {"type": "http.request", "body": body, "more_body": False},
            {"type": "http.request", "body": b"", "more_body": False},
        ],
        headers=headers,
    )


def refuse_appends_to(ran: list[Request]):
    """A call_next double that records invocation -- the app-must-not-run
    assertion reads the list empty afterward."""

    async def call_next(req: Request) -> Response:
        ran.append(req)
        return Response("")

    return call_next


def refuse_never(caller):
    """A call_next double whose invocation fails the test immediately."""

    async def call_next(req: Request) -> Response:
        raise AssertionError(caller)

    return call_next


async def pass_through(request: Request) -> Response:
    """The call_next double that never reads the body."""
    return Response("")


async def drain(request: Request, seen: bytearray | None = None) -> int:
    """Read the body to its end, extending ``seen`` per chunk; returns the read count."""
    reads = 0
    while True:
        message = await request.receive()
        reads += 1
        if seen is not None:
            seen.extend(message.get("body", b""))
        if not message.get("more_body", False):
            return reads


def draining_app(seen: bytearray | None = None):
    """A call_next double that drains the body, recording it into ``seen`` when given."""

    async def call_next(req: Request) -> Response:
        await drain(req, seen)
        return Response("")

    return call_next


def stalled_receive(event, chunk: bytes = b"x"):
    """A receive double that blocks until ``event`` is set, then delivers one chunk."""

    async def receive() -> Message:
        await event.wait()
        return {"type": "http.request", "body": chunk, "more_body": True}

    return receive


def popping_receive(messages):
    """A receive that pops the scripted messages, asserting none was read past."""

    async def receive():
        assert messages, "the app read past the client's terminating message"
        return messages.pop(0)

    return receive


def timeline_with_messages(*, body: bytes = b"X", count: int = 100, advance: float = 300.0):
    """One timeline, its scripted messages, and a clock-advancing receive."""
    from tests._clocks import Timeline

    timeline = Timeline()
    messages = [{"type": "http.request", "body": body, "more_body": True} for _ in range(count)]

    async def receive():
        timeline.advance(advance)
        if messages:
            return messages.pop(0)
        return {"type": "http.request", "body": b"", "more_body": False}

    return timeline, messages, receive


def dribble_receive(timeline=None, *, limit: int | None = 3):
    """A chunked receive advancing ``timeline`` each read, with a callable delivery count."""
    delivered = 0

    async def receive():
        nonlocal delivered
        if timeline is not None:
            timeline.advance(300.0)
        delivered += 1
        more = True if limit is None else delivered < limit
        return {"type": "http.request", "body": b"x", "more_body": more}

    return receive, lambda: delivered


def dribble_then_stall_receive(stalled, *, delay: float | None = None):
    """A receive delivering three chunks then stalling; optional delay per chunk."""
    delivered = 0

    async def receive():
        nonlocal delivered
        if delivered < 3:
            delivered += 1
            if delay is not None:
                await asyncio.sleep(delay)
            return {"type": "http.request", "body": b"X", "more_body": True}
        await stalled.wait()
        raise AssertionError("unreachable: the window must fire first")

    return receive


def empty_response() -> Response:
    """An empty 200 response for middleware call_next doubles."""
    return Response("")
