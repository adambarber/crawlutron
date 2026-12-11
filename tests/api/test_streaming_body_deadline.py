"""A declared body's idle window is per read: app time and delivery never trip it (#2118)."""

from __future__ import annotations

import asyncio
import json

import pytest
from starlette.responses import Response

import crawlutron_rest.api.middleware as mw
from crawlutron_rest.api.middleware import limit_request_body
from tests._asgi_request import make_request
from tests._clocks import Timeline, lag_clock

DECLARED = 64 * 1024
MAX_BYTES = 16 * 1024 * 1024
WINDOW = 8192


def _stream_request(receive):
    """Declare more than the buffer window so receive() takes the streaming path."""
    return make_request([], headers=[(b"content-length", str(DECLARED).encode())], receive=receive)


def _draining_into(seen: bytearray):
    """An app double that drains the body into ``seen`` until the client ends it."""

    async def call_next(request):
        while True:
            message = await request.receive()
            seen.extend(message.get("body", b""))
            if not message.get("more_body", False):
                break
        return Response("")

    return call_next


def _slow_draining_app(timeline: Timeline, seen: bytearray):
    """An app that runs long BEFORE reading, drains the body, then probes once."""

    async def call_next(request):
        timeline.advance(100.0)  # the app's own work outlives any single window
        while True:
            message = await request.receive()
            seen.extend(message.get("body", b""))
            if not message.get("more_body", False):
                break
        probe = await request.receive()
        seen.extend(probe.get("body", b""))
        return Response("")

    return call_next


@pytest.mark.parametrize(
    "total", [4096, WINDOW, WINDOW + 1, 10_240], ids=["buffered", "at-window", "over-window", "issue-repro"]
)
async def test_a_slow_app_never_consumes_the_idle_window(total):
    """#2118: the window bounds one wait, never the app's own processing time."""
    timeline = Timeline()
    payload = b"m" * total
    request = make_request(
        [{"type": "http.request", "body": payload, "more_body": False}],
        headers=[(b"content-length", str(total).encode())],
    )
    seen = bytearray()

    response = await limit_request_body(
        request, _slow_draining_app(timeline, seen), max_bytes=MAX_BYTES, clock=timeline
    )

    assert response.status_code == 200, response.status_code
    assert bytes(seen) == payload
    assert "Connection" not in response.headers


async def test_a_slow_delivering_client_never_trips_the_idle_window():
    """Each delivered chunk re-arms the window: delivery is progress, not a stall."""
    timeline = Timeline()
    messages = [
        {"type": "http.request", "body": b"ab", "more_body": True},
        {"type": "http.request", "body": b"cd", "more_body": False},
    ]

    async def receive():
        timeline.advance(100.0)  # a client delivering a chunk every 100 seconds
        return messages.pop(0)

    request = make_request([], headers=[(b"content-length", b"4")], receive=receive)
    seen = bytearray()

    response = await limit_request_body(request, _draining_into(seen), max_bytes=MAX_BYTES, clock=timeline)

    assert response.status_code == 200, response.status_code
    assert bytes(seen) == b"abcd"


async def test_a_stalled_streaming_read_is_a_named_refusal():
    """A client that stops delivering is named as a stall, never as the byte cap."""
    stalled = asyncio.Event()

    async def receive():
        await stalled.wait()
        return {"type": "http.request", "body": b"x" * 1024, "more_body": True}

    request = _stream_request(receive)

    response = await limit_request_body(
        request,
        _draining_into(bytearray()),
        max_bytes=MAX_BYTES,
        clock=lag_clock(1_000.0, interval=1_000.0),
    )

    assert response.status_code == 408, response.status_code
    assert response.headers["Connection"] == "close"
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_timeout", envelope
    assert "stall" in envelope["message"].lower(), envelope
    assert "details" not in envelope or "max_bytes" not in envelope["details"], envelope


async def test_non_request_message_refuses_streamed_body():
    """Kills mutant: forwarding a disconnect as body bytes (middleware.py:209)."""

    async def receive():
        return {"type": "http.disconnect"}

    request = _stream_request(receive)
    response = await limit_request_body(request, _draining_into(bytearray()), max_bytes=MAX_BYTES)
    assert response.status_code == 413, "middleware.py:209: a non-request message must answer 413"
    assert response.headers["Connection"] == "close"


async def test_a_truncated_declared_body_is_refused_naming_the_cap():
    """A body that ends early is still the 413's, even when the error crosses a task group."""
    payload = b"m" * 10_240
    request = make_request(
        [
            {"type": "http.request", "body": payload[:100], "more_body": True},
            {"type": "http.request", "body": b"", "more_body": False},
        ],
        headers=[(b"content-length", str(len(payload)).encode())],
    )

    response = await limit_request_body(request, _draining_into(bytearray()), max_bytes=MAX_BYTES)

    assert response.status_code == 413, response.text if hasattr(response, "text") else response.status_code
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_too_large"
    assert envelope["details"] == {"max_bytes": mw.MAX_REQUEST_BODY_BYTES}


async def test_the_streaming_receive_hands_the_terminating_message_to_the_app():
    """The exact #2118 mechanism: a message read by the wrapper is never dropped."""
    declared = WINDOW + 100
    messages: list[dict[str, object]] = [
        {"type": "http.request", "body": b"x" * declared, "more_body": True},
        {"type": "http.request", "body": b"", "more_body": False},
    ]

    async def receive():
        assert messages, "the app read past the client's terminating message"
        return messages.pop(0)

    request = make_request([], headers=[(b"content-length", str(declared).encode())], receive=receive)
    seen: list[dict[str, object]] = []

    async def call_next(req):
        while True:
            message = await req.receive()
            seen.append(message)
            if not message.get("more_body", False):
                break
        return Response("")

    response = await limit_request_body(request, call_next, max_bytes=MAX_BYTES)
    assert response.status_code == 200
    assert seen[-1] == {"type": "http.request", "body": b"", "more_body": False}


async def test_the_post_declaration_flow_through_is_still_capped():
    """#666 survives: after the declaration the app may read, but only the capped excess."""
    declared = WINDOW + 100
    messages: list[dict[str, object]] = [
        {"type": "http.request", "body": b"x" * declared, "more_body": True},
        {"type": "http.request", "body": b"y" * 40, "more_body": True},
        {"type": "http.request", "body": b"", "more_body": False},
    ]
    request = make_request(messages, headers=[(b"content-length", str(declared).encode())])
    seen = bytearray()

    response = await limit_request_body(request, _draining_into(seen), max_bytes=declared + 10)

    assert response.status_code == 200
    assert bytes(seen) == b"x" * declared + b"y" * 10


async def test_an_undeclared_chunked_body_is_unaffected():
    """No Content-Length never installs the second receive: the capped path is untouched."""
    messages: list[dict[str, object]] = [
        {"type": "http.request", "body": b"a" * 100, "more_body": True},
        {"type": "http.request", "body": b"b" * 100, "more_body": True},
        {"type": "http.request", "body": b"", "more_body": False},
    ]
    request = make_request(messages)
    seen = bytearray()

    response = await limit_request_body(request, _draining_into(seen), max_bytes=MAX_BYTES)

    assert response.status_code == 200
    assert bytes(seen) == b"a" * 100 + b"b" * 100


async def test_a_non_framing_app_error_is_not_swallowed():
    """Only a body failure becomes a refusal; every other app error propagates."""
    request = make_request(
        [{"type": "http.request", "body": b"abcd", "more_body": False}],
        headers=[(b"content-length", b"4")],
    )

    async def call_next(req):
        raise ValueError("not a framing error")

    with pytest.raises(ValueError, match="not a framing error"):
        await limit_request_body(request, call_next, max_bytes=MAX_BYTES)


async def test_a_stalled_post_declaration_read_is_a_named_refusal(monkeypatch):
    """A buffered declaration whose app read stalls after the replay is a stall, not the cap.

    The wait is real but tiny: a stall is time passing inside an await, so the window's
    VALUE is seamed while the wait itself must still elapse.
    """
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 0.05)
    messages: list[dict[str, object]] = [{"type": "http.request", "body": b"abcd", "more_body": True}]
    stalled = asyncio.Event()

    async def receive():
        if messages:
            return messages.pop(0)
        await stalled.wait()
        raise AssertionError("unreachable: the window must fire first")

    request = make_request([], headers=[(b"content-length", b"4")], receive=receive)
    response = await limit_request_body(request, _draining_into(bytearray()), max_bytes=MAX_BYTES)

    assert response.status_code == 408, response.status_code
    assert response.headers["Connection"] == "close"
