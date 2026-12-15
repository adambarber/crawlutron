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
from tests._clocks import await_signalled
from tests._fetcher_factories import make_crawl_payload
from tests._job_harnesses import STORE_HANG_GUARD_SECONDS
from tests.factories.client import isolation_client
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
    #: Set once a page fetch is parked at the hold: the server runs in its own
    #: thread, so this is a thread event bridged by the test, never a poll.
    parked = threading.Event()
    active = 0
    peak = 0

    @classmethod
    def reset(cls):
        """Zero the counters and re-arm the hold for the next test."""
        with cls.lock:
            cls.active = cls.peak = 0
        cls.release = threading.Event()
        cls.parked = threading.Event()

    def do_GET(self):
        cls = type(self)
        with cls.lock:
            cls.active += 1
            cls.peak = max(cls.peak, cls.active)
        try:
            if self.path == "/":
                with cls.lock:
                    cls.parked.set()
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
        #: Set exactly at the third attempt: every crawl has reached the door.
        self.all_attempted = asyncio.Event()
        self._first = True

    async def acquire(self) -> bool:
        self.log.append("attempt")
        if self.log.count("attempt") == 3:
            self.all_attempted.set()
        await self._inner.acquire()
        self.log.append("acquired")
        if self._first:
            self._first = False
            self.parked.set()
            await self.hold.wait()
        return True

    def release(self) -> None:
        self._inner.release()
        self.log.append("released")


async def test_v1_crawl_async_mode_concurrent_limit(tmp_path, monkeypatch):
    """Three concurrent async crawls serialize through a width-1 slot, proven by the
    door log and the probe peak. Own stores: the anonymous quota counts live rows,
    so a shared app would charge this row for an earlier test's crawl.
    """
    from crawlutron.service import async_crawl_runner

    async with isolation_client(tmp_path) as (client, _store, _results, _keys):
        await _concurrent_limit_row(client, monkeypatch, async_crawl_runner)


async def _concurrent_limit_row(client, monkeypatch, async_crawl_runner) -> None:
    """The probe arrangement: hold the width-1 slot, then release and drain."""
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "1")
    # The cached loop-bound semaphore is rebuilt from the new width.
    process_state.reset_all_process_state()
    OverlapProbeHandler.reset()
    server = spawn_threaded_server(OverlapProbeHandler)
    slot = RecordingSlot(async_crawl_runner.async_crawl_semaphore())
    monkeypatch.setattr(async_crawl_runner, "async_crawl_semaphore", lambda _settings=None: slot)
    try:
        payload = make_crawl_payload(f"http://127.0.0.1:{server.server_port}/", async_mode=True)
        submitted = await asyncio.gather(*(accepted_crawl(client, payload) for _ in range(3)))
        await await_signalled(
            slot.all_attempted,
            "all three crawls reached the semaphore",
            guard=STORE_HANG_GUARD_SECONDS,
        )
        # The edge: all three are at the door, so a width-1 slot admits exactly one.
        assert slot.log.count("acquired") == 1, (
            f"the width-1 slot admitted more than one crawl with all three at the door: {slot.log}"
        )
        assert slot.log[:2] == ["attempt", "acquired"], f"observed door order {slot.log}"
        slot.hold.set()
        # Bounded so a wedge cannot strand the worker thread in the default executor.
        parked = await asyncio.to_thread(OverlapProbeHandler.parked.wait, STORE_HANG_GUARD_SECONDS)
        assert parked, "the admitted crawl never reached its page fetch"
        OverlapProbeHandler.release.set()
        for body in submitted:
            request_id = str(body["request_id"])
            response = await poll_crawl_completion(client, request_id)
            assert response.status_code == 200
            assert response.json()["success"] is True
        assert OverlapProbeHandler.peak == 1, "bound not honoured: overlapping crawls"
    finally:
        slot.hold.set()
        OverlapProbeHandler.release.set()
        server.shutdown()
        server.server_close()
        OverlapProbeHandler.reset()
