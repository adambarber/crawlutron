"""The undeclared body path must honour BODY_DEADLINE_SECONDS: a slow-post client
cannot pin the middleware task indefinitely (#1589)."""

from __future__ import annotations

import asyncio

from starlette.responses import Response

import crawlutron_rest.api.middleware as mw
from crawlutron_rest.api.middleware import limit_request_body
from tests._asgi_request import make_request

MAX_BYTES = 16 * 1024 * 1024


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


async def _run_undeclared(receive, call_next):
    """Undeclared body: no Content-Length header."""
    request = make_request([], receive=receive)
    return await asyncio.wait_for(limit_request_body(request, call_next, max_bytes=MAX_BYTES), timeout=5.0)


async def test_undeclared_stalled_receive_hits_deadline(monkeypatch):
    """A stalled receive on undeclared path answers 413 within the deadline."""
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 0.05)
    stalled = asyncio.Event()

    async def receive():
        await stalled.wait()
        return {"type": "http.request", "body": b"x", "more_body": True}

    response = await _run_undeclared(receive, _draining_app())
    assert response.status_code == 413, "undeclared stalled receive must answer 413"
    assert response.headers["Connection"] == "close"


async def test_undeclared_slow_but_complete_within_budget_succeeds(monkeypatch):
    """A slow-but-complete undeclared body within deadline succeeds."""
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 1.0)
    delivered = 0

    async def receive():
        nonlocal delivered
        if delivered < 3:
            delivered += 1
            await asyncio.sleep(0.01)
            return {"type": "http.request", "body": b"x", "more_body": True}
        return {"type": "http.request", "body": b"", "more_body": False}

    response = await _run_undeclared(receive, _draining_app())
    assert response.status_code == 200, "slow but complete undeclared body must succeed"


async def test_undeclared_truncation_drains_within_deadline(monkeypatch):
    """Undeclared body truncation path drains within the deadline."""
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 0.1)

    async def receive():
        # First chunk exceeds cap, triggers truncation
        return {"type": "http.request", "body": b"x" * (MAX_BYTES + 100), "more_body": True}

    request = make_request([], receive=receive)
    call_next = _draining_app()

    response = await asyncio.wait_for(
        limit_request_body(request, call_next, max_bytes=MAX_BYTES), timeout=5.0
    )
    assert response.status_code == 200
    assert response.headers["Connection"] == "close"


async def test_declared_stalled_receive_hits_deadline(monkeypatch):
    """A stalled receive on declared path answers 413 within the deadline - baseline."""
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 0.05)
    stalled = asyncio.Event()

    async def receive():
        await stalled.wait()
        return {"type": "http.request", "body": b"x", "more_body": True}

    request = make_request([], headers=[(b"content-length", b"100")], receive=receive)
    call_next = _draining_app()

    response = await asyncio.wait_for(
        limit_request_body(request, call_next, max_bytes=MAX_BYTES), timeout=5.0
    )
    assert response.status_code == 413, "declared stalled receive must answer 413"
    assert response.headers["Connection"] == "close"
