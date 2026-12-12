"""The undeclared body path is bounded per read and per body: a stalled client
meets the idle window (#1589), and a client that keeps delivering still meets the
aggregate budget (#2118)."""

from __future__ import annotations

import asyncio
import json

from starlette.responses import Response

import crawlutron_rest.api.middleware as mw
from crawlutron_rest.api.middleware import limit_request_body
from tests._asgi_request import make_request
from tests._clocks import Timeline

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


async def _run_undeclared(receive, call_next, *, clock=None):
    """Undeclared body: no Content-Length header."""
    request = make_request([], receive=receive)
    return await asyncio.wait_for(
        limit_request_body(request, call_next, max_bytes=MAX_BYTES, clock=clock), timeout=5.0
    )


async def test_undeclared_stalled_receive_is_a_named_refusal(monkeypatch):
    """A stalled receive on the undeclared path names the stall, never the byte cap."""
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 0.05)
    stalled = asyncio.Event()

    async def receive():
        await stalled.wait()
        return {"type": "http.request", "body": b"x", "more_body": True}

    response = await _run_undeclared(receive, _draining_app(), clock=Timeline())

    assert response.status_code == 408, response.status_code
    assert response.headers["Connection"] == "close"
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_timeout", envelope
    assert "stall" in envelope["message"].lower(), envelope


async def test_undeclared_slow_but_complete_delivery_succeeds(monkeypatch):
    """A client that keeps delivering re-arms the window on every read."""
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 10_000.0)
    timeline = Timeline()
    delivered = 0

    async def receive():
        nonlocal delivered
        timeline.advance(100.0)
        if delivered < 3:
            delivered += 1
            await asyncio.sleep(0)
            return {"type": "http.request", "body": b"x", "more_body": True}
        return {"type": "http.request", "body": b"", "more_body": False}

    response = await _run_undeclared(receive, _draining_app(), clock=timeline)

    assert response.status_code == 200, "slow but complete undeclared body must succeed"
    assert "Connection" not in response.headers


async def test_undeclared_truncation_drains_within_deadline():
    """Undeclared body truncation path drains and closes the connection."""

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


async def test_undeclared_dribbler_meets_the_aggregate_budget(monkeypatch):
    """The capped arm is armed from the injected clock: a dribbler meets the total.

    Kills mutant: capped-arm ``clock=clock`` -> ``clock=None`` (the timeline
    stops bounding it and the dribbler drains to 200).
    """
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 250.0)
    timeline = Timeline()
    delivered = 0

    async def receive():
        nonlocal delivered
        timeline.advance(300.0)
        delivered += 1
        return {"type": "http.request", "body": b"x", "more_body": delivered < 3}

    response = await _run_undeclared(receive, _draining_app(), clock=timeline)

    assert response.status_code == 413, response.status_code
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_body_deadline", envelope
    assert delivered == 1, "the aggregate fired before the dribbler completed"


async def test_undeclared_read_past_the_total_is_reclassified_from_the_wait(monkeypatch):
    """A clock jump past the total is the aggregate's, reclassified from the wait.

    Kills mutant: classify every timeout as a stall -- the negative window then
    answers 408 instead of the aggregate 413.
    """
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 250.0)
    timeline = Timeline()
    delivered = 0

    async def receive():
        nonlocal delivered
        delivered += 1
        return {"type": "http.request", "body": b"x", "more_body": delivered < 3}

    async def call_next(request):
        timeline.advance(300.0)  # the clock jumps past the total before any read
        return await _drain_to_end(request)

    response = await _run_undeclared(receive, call_next, clock=timeline)

    assert response.status_code == 413, response.status_code
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_body_deadline", envelope
    assert delivered == 0, "the expired budget must refuse before the read"


async def test_app_time_counts_toward_the_aggregate_contract(monkeypatch):
    """The aggregate is the request's total budget: app time between reads counts.

    Kills mutant: re-arm the total on every read -- the app's own time then stops
    consuming the budget and the continuing body drains to 200.
    """
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 250.0)
    timeline = Timeline()
    delivered = 0

    async def receive():
        nonlocal delivered
        delivered += 1
        return {"type": "http.request", "body": b"x", "more_body": delivered < 3}

    async def slow_app(request):
        timeline.advance(400.0)  # the app's own work outlives the whole aggregate
        await _drain_to_end(request)
        return Response("")

    response = await _run_undeclared(receive, slow_app, clock=timeline)

    assert response.status_code == 413, response.status_code
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_body_deadline", envelope
    assert delivered == 0, "the aggregate must fire before the continuing body is read"


async def test_declared_stalled_receive_is_a_named_refusal(monkeypatch):
    """A stalled receive on the declared path names the stall - baseline."""
    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 0.05)
    stalled = asyncio.Event()

    async def receive():
        await stalled.wait()
        return {"type": "http.request", "body": b"x", "more_body": True}

    request = make_request([], headers=[(b"content-length", b"100")], receive=receive)
    call_next = _draining_app()

    response = await asyncio.wait_for(
        limit_request_body(
            request,
            call_next,
            max_bytes=MAX_BYTES,
            clock=Timeline(),
        ),
        timeout=5.0,
    )
    assert response.status_code == 408, "declared stalled receive must answer the stall"
    assert response.headers["Connection"] == "close"
