"""The aggregate is the REQUEST's total: every body arm shares one pinned deadline (#2118)."""

from __future__ import annotations

import json
import time

import pytest
from starlette.responses import Response

import crawlutron_rest.api.middleware as mw
from crawlutron_rest.api.middleware import limit_request_body
from tests._asgi_request import make_request, pass_through
from tests._clocks import Timeline

MAX_BYTES = 16 * 1024 * 1024
WINDOW = 8192


def _terminating() -> dict[str, object]:
    return {"type": "http.request", "body": b"", "more_body": False}


async def test_one_total_bounds_the_collect_and_capped_arms_together(monkeypatch):
    """The capped arm after a buffered collect shares the collect's total.

    Kills mutant: the post-replay capped arm re-derives its own total
    (``deadline=deadline`` replaced by a fresh ``clock() + TOTAL``).
    """
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 250.0)
    timeline = Timeline()
    messages = iter(
        [
            {"type": "http.request", "body": b"abcd", "more_body": True},
            _terminating(),
        ]
    )

    async def receive():
        message = next(messages)
        if message.get("more_body"):
            timeline.advance(200.0)  # the client's first delivery outlives most of the total
        return message

    request = make_request([], headers=[(b"content-length", b"4")], receive=receive)

    async def call_next(req):
        message = await req.receive()
        assert message.get("more_body"), message
        timeline.advance(60.0)  # app time counts against the same total
        while (await req.receive()).get("more_body", False):
            pass
        return Response("")

    response = await limit_request_body(request, call_next, max_bytes=MAX_BYTES, clock=timeline)

    assert response.status_code == 413, response.status_code
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_body_deadline", envelope


@pytest.mark.parametrize("declared", [WINDOW + 1, 4], ids=["post-declaration-stream", "post-replay"])
async def test_a_post_declaration_read_shares_the_request_total(monkeypatch, declared):
    """The capped arm armed after a declared body reads the injected clock.

    Kills mutant: ``clock=clock`` -> ``clock=None`` at that arm: the timeline then
    no longer bounds it and the read drains to 200.
    """
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 250.0)
    timeline = Timeline(start=time.monotonic())  # the deadline and the arm share one scale
    messages = iter(
        [
            {"type": "http.request", "body": b"x" * declared, "more_body": True},
            _terminating(),
        ]
    )

    async def receive():
        return next(messages)

    request = make_request([], headers=[(b"content-length", str(declared).encode())], receive=receive)

    async def call_next(req):
        timeline.advance(200.0)  # app time before the declaration read ...
        message = await req.receive()
        assert message.get("more_body"), message
        timeline.advance(100.0)  # ... plus the rest: the request total is now spent
        await req.receive()
        return Response("")

    response = await limit_request_body(request, call_next, max_bytes=MAX_BYTES, clock=timeline)

    assert response.status_code == 413, response.status_code
    envelope = json.loads(bytes(response.body))
    assert envelope["code"] == "request_body_deadline", envelope


async def test_the_conflicting_length_drain_shares_the_request_total(monkeypatch):
    """The pre-refusal drain of a contradictory body stops at the request total.

    Kills mutant: ``clock=clock`` -> ``clock=None`` at that drain (it then drains
    the whole client body on a fresh budget).
    """
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 250.0)
    timeline = Timeline()
    messages = [{"type": "http.request", "body": b"X", "more_body": True} for _ in range(100)]

    async def receive():
        timeline.advance(300.0)
        if messages:
            return messages.pop(0)
        return _terminating()

    request = make_request(
        [], headers=[(b"content-length", b"10"), (b"content-length", b"20")], receive=receive
    )
    response = await limit_request_body(request, pass_through, max_bytes=MAX_BYTES, clock=timeline)

    assert response.status_code == 413, response.status_code
    assert len(messages) == 99, len(messages)  # one read, then the shared total stopped the drain


async def test_the_post_overflow_drain_shares_the_request_total(monkeypatch):
    """The drain after a split declaration stops at the request total too.

    Kills mutant: ``clock=clock`` (or a re-derived ``deadline``) at that drain.
    """
    monkeypatch.setattr(mw, "BODY_TOTAL_DEADLINE_SECONDS", 250.0)
    timeline = Timeline(start=time.monotonic())  # the deadline and the arm share one scale
    messages = [{"type": "http.request", "body": b"AAAA", "more_body": True}] + [
        {"type": "http.request", "body": b"X", "more_body": True} for _ in range(100)
    ]

    async def receive():
        if not messages:
            return _terminating()
        message = messages.pop(0)
        timeline.advance(300.0)
        return message

    request = make_request([], headers=[(b"content-length", b"2")], receive=receive)
    response = await limit_request_body(request, pass_through, max_bytes=MAX_BYTES, clock=timeline)

    assert response.status_code == 200, response.status_code
    assert response.headers["Connection"] == "close"
    assert len(messages) == 100, len(messages)  # one split delivery, then the drain stopped
