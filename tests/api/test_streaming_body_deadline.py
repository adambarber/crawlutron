"""A declared body's idle window is per read: app time and delivery never trip it (#2118)."""

from __future__ import annotations

import asyncio
import json

import pytest
from starlette.responses import Response

import crawlutron_rest.api.middleware as mw
from crawlutron_rest.api.middleware import limit_request_body
from tests._asgi_request import make_request
from tests._clocks import HANG_GUARD_SECONDS, Timeline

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
        assert probe.get("type") == "http.disconnect", probe
        seen.extend(probe.get("body", b""))
        return Response("")

    return call_next


@pytest.mark.parametrize(
    "total", [4096, WINDOW, WINDOW + 1, 10_240], ids=["buffered", "at-window", "over-window", "issue-repro"]
)
async def test_a_slow_app_never_consumes_the_idle_window(monkeypatch, total):
    """#2118: the window bounds one wait, never the app's own processing time."""
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 10_000.0)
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


async def test_a_slow_delivering_client_never_trips_the_idle_window(monkeypatch):
    """Each delivered chunk re-arms the window: delivery is progress, not a stall."""
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 10_000.0)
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


async def test_a_stalled_streaming_read_is_a_named_refusal(monkeypatch):
    """A client that stops delivering is named as a stall, never as the byte cap.

    The window value is seamed while the wait itself is real time: the pending read
    expires because the window elapsed, not because a clock read went negative.
    """
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 0.05)
    stalled = asyncio.Event()

    async def receive():
        await stalled.wait()
        return {"type": "http.request", "body": b"x" * 1024, "more_body": True}

    request = _stream_request(receive)

    response = await asyncio.wait_for(
        limit_request_body(request, _draining_into(bytearray()), max_bytes=MAX_BYTES, clock=Timeline()),
        timeout=HANG_GUARD_SECONDS,
    )

    assert response.status_code == 408, response.status_code
    assert response.headers["Connection"] == "close"
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_timeout", envelope
    assert "stall" in envelope["message"].lower(), envelope
    assert "details" not in envelope or "max_bytes" not in envelope["details"], envelope


async def test_a_dribbling_streaming_client_is_refused_by_the_total_budget(monkeypatch):
    """Progress re-arms the idle window, never the aggregate: a dribbler meets the total.

    Kills mutant: delete the aggregate check -- this row drains the declared body
    and answers 200 instead of the named aggregate refusal.
    """
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 250.0)
    timeline = Timeline()
    declared = WINDOW + 1
    chunks = iter([b"x" * 8000, b"y" * (declared - 8000)])

    async def receive():
        timeline.advance(300.0)  # one delivered chunk outlives the whole total
        body = next(chunks)
        return {"type": "http.request", "body": body, "more_body": len(body) == 8000}

    request = make_request([], headers=[(b"content-length", str(declared).encode())], receive=receive)
    seen = bytearray()

    response = await limit_request_body(request, _draining_into(seen), max_bytes=MAX_BYTES, clock=timeline)

    assert response.status_code == 413, response.status_code
    assert response.headers["Connection"] == "close"
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_body_deadline", envelope
    assert bytes(seen) == b"x" * 8000, "the aggregate fired before the body completed"


async def test_a_dribbling_buffered_client_is_refused_by_the_total_budget(monkeypatch):
    """The buffered collect path is under the same aggregate, not only the stream.

    Kills mutant: check the total only in the streaming wrapper -- this row answers 200.
    """
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 250.0)
    timeline = Timeline()
    delivered = 0

    async def receive():
        nonlocal delivered
        timeline.advance(300.0)
        delivered += 1
        return {"type": "http.request", "body": b"x", "more_body": True}

    request = make_request([], headers=[(b"content-length", b"100")], receive=receive)

    response = await limit_request_body(
        request, _draining_into(bytearray()), max_bytes=MAX_BYTES, clock=timeline
    )

    assert response.status_code == 413, response.status_code
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_body_deadline", envelope
    assert delivered < 100, "the aggregate fired before the body completed"


async def test_a_pending_read_that_outlives_the_total_is_the_aggregate_refusal(monkeypatch):
    """A wait bounded by the total is the aggregate's, never the idle window's.

    Kills mutant: classify every timeout as a stall -- this row answers 408.
    """
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 0.02)
    stalled = asyncio.Event()

    async def receive():
        await stalled.wait()
        return {"type": "http.request", "body": b"", "more_body": False}

    request = _stream_request(receive)

    response = await asyncio.wait_for(
        limit_request_body(request, _draining_into(bytearray()), max_bytes=MAX_BYTES, clock=Timeline()),
        timeout=HANG_GUARD_SECONDS,
    )

    assert response.status_code == 413, response.status_code
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_body_deadline", envelope


async def _captured_refusal(request, *, clock, reads: int = 1) -> Exception:
    """Run one body arm and return the error a real read raised, before the ladder maps it."""
    captured: list[Exception] = []

    async def call_next(req):
        for _ in range(reads):
            try:
                await req.receive()
            except Exception as error:
                captured.append(error)
                break
        return Response("")

    await limit_request_body(request, call_next, max_bytes=MAX_BYTES, clock=clock)
    assert captured, f"no read raised within {reads}"
    return captured[0]


async def _the_three_refusals(monkeypatch) -> list[Exception]:
    """One real exception per refusal kind, in ladder order: stall, budget, framing."""
    stalled = asyncio.Event()

    async def stalling():
        await stalled.wait()
        return {"type": "http.request", "body": b"x", "more_body": True}

    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 10_000.0)
    stall = await _captured_refusal(_stream_request(stalling), clock=Timeline())

    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 250.0)
    timeline = Timeline()

    async def dribbling():
        timeline.advance(300.0)
        return {"type": "http.request", "body": b"x", "more_body": True}

    budget = await _captured_refusal(_stream_request(dribbling), clock=timeline, reads=2)

    async def disconnecting():
        return {"type": "http.disconnect"}

    framing = await _captured_refusal(_stream_request(disconnecting), clock=Timeline())
    return [stall, budget, framing]


@pytest.mark.parametrize(
    ("members", "status", "code"),
    [((0, 1, 2), 408, "request_timeout"), ((1, 2), 413, "request_body_deadline")],
    ids=["stall-budget-framing", "budget-framing"],
)
async def test_the_refusal_ladder_orders_a_mixed_group(monkeypatch, members, status, code):
    """A mixed group answers the first rung: stall, then budget, then framing.

    Kills mutant: reorder the ladder -- each group then answers a later rung's
    named refusal instead of the pinned one.
    """
    errors = await _the_three_refusals(monkeypatch)
    group = ExceptionGroup("mixed", [errors[index] for index in members])

    async def call_next(request):
        raise group

    response = await limit_request_body(make_request([]), call_next, max_bytes=MAX_BYTES, clock=Timeline())

    assert response.status_code == status, response.status_code
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == code, envelope


async def test_a_slow_app_inside_the_total_is_admitted(monkeypatch):
    """The total bounds the body, not the app's own work inside its budget."""
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 250.0)
    timeline = Timeline()
    payload = b"m" * 4096
    request = make_request(
        [{"type": "http.request", "body": payload, "more_body": False}],
        headers=[(b"content-length", str(len(payload)).encode())],
    )
    seen = bytearray()

    response = await limit_request_body(
        request, _slow_draining_app(timeline, seen), max_bytes=MAX_BYTES, clock=timeline
    )

    assert response.status_code == 200, response.status_code
    assert bytes(seen) == payload


async def test_non_request_message_refuses_streamed_body():
    """Kills mutant: forwarding a disconnect as body bytes (_declared_stream_receive)."""

    async def receive():
        return {"type": "http.disconnect"}

    request = _stream_request(receive)
    response = await limit_request_body(request, _draining_into(bytearray()), max_bytes=MAX_BYTES)
    assert response.status_code == 413, "_declared_stream_receive: a non-request message must answer 413"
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
