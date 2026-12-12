"""The fast_sleeps leak detector: a sibling monkeypatch of asyncio.sleep must
not re-install a stale fast sleep over the suite's sleep for later tests.
"""

import asyncio
import json
import time

import pytest
from starlette.types import Message

import tests.conftest as cf
from crawlutron_rest.api.middleware import limit_request_body
from tests._asgi_request import make_request, refuse_never


def test_body_monkeypatches_sleep(monkeypatch):
    async def fake_sleep(delay, *args, **kwargs):
        await asyncio.sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)


@pytest.mark.real_sleeps
def test_sleep_is_still_real():
    # The bound sleep is the stable dispatcher (never a sibling's captured
    # restore), and the fast mode is OFF for a real_sleeps-marked test.
    assert asyncio.sleep is cf._dispatched_asyncio_sleep, asyncio.sleep
    assert cf._SLEEP_MODE["fast"] is False, cf._SLEEP_MODE


def test_fast_mode_zeroes_sleeps_for_unmarked_tests():
    # The dispatcher is also what unmarked tests run under: fast mode on.
    assert cf._SLEEP_MODE["fast"] is True, cf._SLEEP_MODE
    assert asyncio.sleep is cf._dispatched_asyncio_sleep, asyncio.sleep


def test_sibling_time_sleep_monkeypatch_cannot_starve_the_real_one(monkeypatch):
    """The time.sleep half of the chokepoint: a sibling's monkeypatch captures
    the dispatcher too, and its restore must not leave fast mode stuck ON."""

    def fake_sleep(delay=None):
        pass

    monkeypatch.setattr(time, "sleep", fake_sleep)


@pytest.mark.real_sleeps
def test_time_sleep_is_real_after_a_sibling_monkeypatch(monkeypatch):
    # Boundary: fast mode OFF means the real primitive took the request, never
    # the fast-mode no-op. The REQUEST is the observable, not elapsed time.
    requests: list[float] = []
    monkeypatch.setattr(cf, "_REAL_TIME_SLEEP", requests.append)
    time.sleep(0.01)
    assert requests == [0.01], f"the real time.sleep never took the request: {requests}"


@pytest.mark.real_sleeps
async def test_stall_refusal_survives_a_sibling_sleep_monkeypatch(monkeypatch):
    """The real victim shape, run AFTER a sibling patched asyncio.sleep: the
    dribble must really sleep, then the stall must really meet the idle window."""
    import crawlutron_rest.api.middleware as mw

    monkeypatch.setattr(mw, "BODY_DEADLINE_SECONDS", 0.05)
    genuine = cf._ORIGINAL_ASYNCIO_SLEEP
    requests: list[float] = []

    async def recording(delay=None, *args, **kwargs):
        if delay is not None:
            requests.append(delay)
        await genuine(delay if delay is not None else 0)

    monkeypatch.setattr(cf, "_ORIGINAL_ASYNCIO_SLEEP", recording)
    delivered = 0
    stalled = asyncio.Event()

    async def dribble_then_stall() -> Message:
        nonlocal delivered
        if delivered < 3:
            delivered += 1
            await asyncio.sleep(0.01)
            return {"type": "http.request", "body": b"X", "more_body": True}
        await stalled.wait()
        raise AssertionError("unreachable: the window must fire first")

    request = make_request([], headers=[(b"content-length", b"100")], receive=dribble_then_stall)

    async def probe():
        return await limit_request_body(
            request, refuse_never("refused bodies never reach the app"), max_bytes=1024
        )

    response = await asyncio.wait_for(probe(), timeout=5.0)
    assert response.status_code == 408
    assert response.headers["Connection"] == "close"
    assert json.loads(bytes(response.body))["code"] == "request_timeout"
    # The dribble's own sleep reached the real primitive; it was not zeroed.
    assert 0.01 in requests, f"the real asyncio.sleep never took a dribble: {requests}"
