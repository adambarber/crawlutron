"""A fake clock and fake sleepers for SDK deadline tests."""

from __future__ import annotations

from collections.abc import Callable

import httpx

from crawlutron_sdk._deadline import Timing

_ACCEPTED_BODY = {"status": "accepted", "request_id": "abc", "status_url": "/v1/crawl/abc"}
_SUCCESS_BODY = {
    "request_id": "abc",
    "submitted_count": 1,
    "policy_schema_version": "1",
    "success": True,
    "results": [],
}


def granted_read_timeout(request: httpx.Request) -> float | None:
    """The read timeout httpx carries on the request, or ``None`` when unbounded."""
    extensions = request.extensions.get("timeout")
    if not isinstance(extensions, dict):
        return None
    read = extensions.get("read")
    return float(read) if isinstance(read, (int, float)) else None


class DeadlineHarness:
    """One fake clock plus the fake sleepers a client waits through."""

    EPSILON = 1e-9

    def __init__(self) -> None:
        self._now = 0.0
        self.requested_timeouts: list[float | None] = []
        self.requested_sleeps: list[float] = []

    def timing(self) -> Timing:
        """A timing seam bound to this harness's fake clock and sleepers."""
        return Timing(clock=self.clock, sleep=self.sleep, async_sleep=self.async_sleep)

    def clock(self) -> float:
        """The fake monotonic clock."""
        return self._now

    @property
    def elapsed(self) -> float:
        """Total fake time spent so far."""
        return self._now

    def sleep(self, delay: float) -> None:
        """Record a requested sleep and spend exactly that much fake time."""
        requested = max(0.0, delay)
        self.requested_sleeps.append(requested)
        self._now += requested

    async def async_sleep(self, delay: float) -> None:
        """Record a requested await and spend exactly that much fake time."""
        self.sleep(delay)

    def poll_handler(
        self, *, cost: float = 0.0, status: int = 202
    ) -> Callable[[httpx.Request], httpx.Response]:
        """A result endpoint that answers ``status`` after ``cost`` fake seconds.

        A ``cost`` beyond the timeout the client granted fails the read, exactly
        as a real socket does, and spends that whole granted window.
        """
        body = _ACCEPTED_BODY if status == 202 else _SUCCESS_BODY

        def handler(request: httpx.Request) -> httpx.Response:
            granted = granted_read_timeout(request)
            self.requested_timeouts.append(granted)
            if granted is not None and cost > granted:
                self._now += granted
                raise httpx.ReadTimeout("budget expired mid-fetch", request=request)
            self._now += cost
            return httpx.Response(status, json=body)

        return handler

    def sequence_handler(
        self, states: list[int], *, cost: float = 0.0
    ) -> Callable[[httpx.Request], httpx.Response]:
        """Answer each poll with the next status in ``states``."""
        pending = list(states)

        def handler(request: httpx.Request) -> httpx.Response:
            granted = granted_read_timeout(request)
            self.requested_timeouts.append(granted)
            if granted is not None and cost > granted:
                self._now += granted
                raise httpx.ReadTimeout("budget expired mid-fetch", request=request)
            self._now += cost
            status = pending.pop(0) if pending else 200
            return httpx.Response(status, json=_ACCEPTED_BODY if status == 202 else _SUCCESS_BODY)

        return handler
