"""A declared body above the buffer window must honour its streaming deadline (#1486)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.responses import Response

import crawlutron_rest.api.middleware as mw
from crawlutron_rest.api.middleware import limit_request_body
from tests._asgi_request import make_request
from tests._mcp_wire_helpers import _body, _headers

DECLARED = 64 * 1024
MAX_BYTES = 16 * 1024 * 1024
TICKS = [0.0, 5.0, 5.0, 100.0]


def _stream_request(receive):
    """Declare more than the buffer window so receive() takes the streaming path."""
    return make_request([], headers=[(b"content-length", str(DECLARED).encode())], receive=receive)


async def _drain_to_end(request):
    while True:
        message = await request.receive()
        if not message.get("more_body", False):
            break


def _draining_app():
    async def call_next(request):
        await _drain_to_end(request)
        return Response("")

    return call_next


async def _run(receive, call_next):
    request = _stream_request(receive)
    return await asyncio.wait_for(limit_request_body(request, call_next, max_bytes=MAX_BYTES), timeout=5.0)


async def test_deadline_expiry_refuses_streamed_body(monkeypatch):
    """Kills mutant: removing the streaming deadline check (middleware.py:203)."""
    ticks = iter(TICKS)
    monkeypatch.setattr(mw, "time", SimpleNamespace(monotonic=lambda: next(ticks)))

    async def receive():
        return {"type": "http.request", "body": b"x" * 1024, "more_body": True}

    try:
        response = await _run(receive, _draining_app())
    except TimeoutError:
        pytest.fail("middleware.py:203: expired streaming deadline must answer 413 + Connection: close")
    assert response.status_code == 413, "middleware.py:203: expired streaming deadline must answer 413"
    assert response.headers["Connection"] == "close"


async def test_stalled_receive_hits_the_deadline(monkeypatch):
    """Kills mutant: removing the receive TimeoutError branch (middleware.py:206)."""
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 0.05)
    stalled = asyncio.Event()

    async def receive():
        await stalled.wait()
        return {"type": "http.request", "body": b"x", "more_body": True}

    response = await _run(receive, _draining_app())
    assert response.status_code == 413, "middleware.py:206: a stalled receive must answer 413"
    assert response.headers["Connection"] == "close"


async def test_non_request_message_refuses_streamed_body():
    """Kills mutant: forwarding a disconnect as body bytes (middleware.py:209)."""

    async def receive():
        return {"type": "http.disconnect"}

    response = await _run(receive, _draining_app())
    assert response.status_code == 413, "middleware.py:209: a non-request message must answer 413"
    assert response.headers["Connection"] == "close"


WINDOW = 8192
APP_DEADLINE_SECONDS = 2.0


def _padded_discover(total: int) -> tuple[bytes, dict[str, str]]:
    """A valid server/discover request padded with JSON whitespace to ``total`` bytes."""
    body = _body("server/discover")
    encoded = json.dumps(body).encode()
    assert total > len(encoded)
    return encoded + b" " * (total - len(encoded)), {**_headers(body), "content-type": "application/json"}


def _reading_app(seen: bytearray):
    """A call_next double that drains the body into ``seen`` until the client ends it."""

    async def call_next(request):
        while True:
            message = await request.receive()
            seen.extend(message.get("body", b""))
            if not message.get("more_body", False):
                break
        return Response("")

    return call_next


@pytest.mark.parametrize(
    "total", [4096, WINDOW, WINDOW + 1, 10_240], ids=["buffered", "at-window", "over-window", "issue-repro"]
)
async def test_a_declared_body_is_served_on_both_sides_of_the_window(async_client, monkeypatch, total):
    """#2118: the window is a buffering choice, never a body the app cannot finish reading."""
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", APP_DEADLINE_SECONDS)
    payload, headers = _padded_discover(total)
    response = await async_client.post("/mcp", content=payload, headers=headers)
    assert response.status_code == 200, response.text


async def test_a_truncated_declared_body_is_refused_naming_the_cap(async_client, monkeypatch):
    """A body that ends early is still the 413's, even when the error crosses a task group."""
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", APP_DEADLINE_SECONDS)
    payload, headers = _padded_discover(10_240)
    response = await async_client.post(
        "/mcp", content=payload[:100], headers={**headers, "content-length": "10240"}
    )
    assert response.status_code == 413, response.text
    envelope = response.json()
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

    response = await limit_request_body(request, _reading_app(seen), max_bytes=declared + 10)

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

    response = await limit_request_body(request, _reading_app(seen), max_bytes=MAX_BYTES)

    assert response.status_code == 200
    assert bytes(seen) == b"a" * 100 + b"b" * 100


async def test_a_non_framing_app_error_is_not_swallowed():
    """Only the framing failure becomes a 413; every other app error propagates."""
    request = make_request(
        [{"type": "http.request", "body": b"abcd", "more_body": False}],
        headers=[(b"content-length", b"4")],
    )

    async def call_next(req):
        raise ValueError("not a framing error")

    with pytest.raises(ValueError, match="not a framing error"):
        await limit_request_body(request, call_next, max_bytes=MAX_BYTES)


async def test_a_stalled_post_declaration_read_is_refused_413(monkeypatch):
    """A buffered declaration whose app read runs past the client is still the 413's."""
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 0.05)
    messages: list[dict[str, object]] = [{"type": "http.request", "body": b"abcd", "more_body": True}]
    stalled = asyncio.Event()

    async def receive():
        if messages:
            return messages.pop(0)
        await stalled.wait()
        raise AssertionError("unreachable: the deadline must fire first")

    request = make_request([], headers=[(b"content-length", b"4")], receive=receive)
    response = await limit_request_body(request, _reading_app(bytearray()), max_bytes=MAX_BYTES)
    assert response.status_code == 413
