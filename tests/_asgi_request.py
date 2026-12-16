"""The one ASGI Request builder the body-cap suites share: every test spelled the
same scope and receive-closure, and the copies drifted (jscpd clone-pairs).
"""

import json
from typing import cast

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
