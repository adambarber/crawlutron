"""The async crawl concurrency bound, proven at the door rather than by waiting.

Split out of ``test_async_crawl.py`` at that module's file budget: one arrangement
(a holding page server plus the crawl semaphore) belongs together.
"""

from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler

import pytest

from crawlutron.runtime import process_state
from tests._assertions import accepted_crawl, poll_crawl_completion
from tests._async_harnesses import crawl_api as _crawl_api
from tests._clocks import await_until
from tests._fetcher_factories import make_crawl_payload
from tests.helpers.server import spawn_threaded_server

# The shared client + origin + webhook-sink fixture; the alias keeps the module's
# payload helpers in one place.
crawl_api = _crawl_api


@pytest.fixture(autouse=True)
def _probe_handler_starts_clean():
    """Class-global probe state never crosses a test boundary in this module."""
    OverlapProbeHandler.reset()
    yield
    OverlapProbeHandler.reset()


class OverlapProbeHandler(BaseHTTPRequestHandler):
    """Serves the concurrency probe: page fetches park until the test releases
    them, and the in-flight peak is recorded under a lock."""

    lock = threading.Lock()
    release = threading.Event()
    active = 0
    peak = 0
    parked = 0

    @classmethod
    def reset(cls):
        """Zero the counters and re-arm the hold for the next test."""
        with cls.lock:
            cls.active = cls.peak = cls.parked = 0
        cls.release = threading.Event()

    def do_GET(self):
        cls = type(self)
        with cls.lock:
            cls.active += 1
            cls.peak = max(cls.peak, cls.active)
        try:
            if self.path == "/":
                with cls.lock:
                    cls.parked += 1
                cls.release.wait()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<html>slow</html>")
        finally:
            with cls.lock:
                cls.active -= 1

    def log_message(self, *args):
        pass


class RecordingSlot:
    """The real crawl semaphore, recording attempts in order; the first acquirer
    parks on a test-owned hold so all three attempts are observed (#2017).
    """

    def __init__(self, inner: asyncio.Semaphore) -> None:
        self._inner = inner
        self.log: list[str] = []
        self.hold = asyncio.Event()
        self.parked = asyncio.Event()
        self._first = True

    async def __aenter__(self) -> RecordingSlot:
        self.log.append("attempt")
        await self._inner.acquire()
        self.log.append("acquired")
        if self._first:
            self._first = False
            self.parked.set()
            await self.hold.wait()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self._inner.release()
        self.log.append("released")


async def test_v1_crawl_async_mode_concurrent_limit(crawl_api, monkeypatch):
    """Three concurrent async crawls serialize through a width-1 slot: the door log
    proves the ordering (one acquire before the next attempt), the probe peak that
    no two page fetches overlapped.
    """
    from crawlutron.service import async_crawl_runner

    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "1")
    # The cached loop-bound semaphore is rebuilt from the new width.
    process_state.reset_all_process_state()
    OverlapProbeHandler.reset()
    server = spawn_threaded_server(OverlapProbeHandler)
    slot = RecordingSlot(async_crawl_runner.async_crawl_semaphore())
    monkeypatch.setattr(async_crawl_runner, "async_crawl_semaphore", lambda: slot)
    try:
        payload = make_crawl_payload(f"http://127.0.0.1:{server.server_port}/", async_mode=True)
        submitted = await asyncio.gather(*(accepted_crawl(crawl_api.client, payload) for _ in range(3)))
        await await_until(
            lambda: slot.parked.is_set() and slot.log.count("attempt") == 3,
            "the first acquirer parked with all three crawls at the semaphore",
        )
        # The edge: all three are at the door, so a width-1 slot admits exactly one.
        assert slot.log.count("acquired") == 1, (
            f"the width-1 slot admitted more than one crawl with all three at the door: {slot.log}"
        )
        assert slot.log[:2] == ["attempt", "acquired"], f"observed door order {slot.log}"
        slot.hold.set()
        OverlapProbeHandler.release.set()
        for body in submitted:
            request_id = str(body["request_id"])
            response = await poll_crawl_completion(crawl_api.client, request_id)
            assert response.status_code == 200
            assert response.json()["success"] is True
        assert OverlapProbeHandler.peak == 1, "bound not honoured: overlapping crawls"
    finally:
        slot.hold.set()
        OverlapProbeHandler.release.set()
        server.shutdown()
        server.server_close()
        OverlapProbeHandler.reset()
