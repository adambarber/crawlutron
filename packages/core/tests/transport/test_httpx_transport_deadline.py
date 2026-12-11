"""End-to-end transfer deadline for the httpx fetch hop (issue #1127).

A drip-feeding server stays just under the per-read inactivity timeout, so
httpx's own timeout never trips; only the end-to-end deadline ends the hop.
"""

from __future__ import annotations

import asyncio
import contextlib
import time

import pytest

from crawlutron.transport import http_client_pool, httpx_transport
from crawlutron.transport.httpx_transport import HttpxTransport
from crawlutron.transport.transport import FetchRequest, FetchResult
from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, NamedRegistry, TaskScope
from tests._policy_factories import canonical
from tests._timing_harnesses import await_until

_DRIP_INTERVAL = 0.005
_END_TO_END_SECONDS = 0.5
_WAIT_FOR_BOUND = 5.0  # outer hang guard; never asserted against


@pytest.fixture(autouse=True)
def _allow_private_targets(monkeypatch):
    """Loopback targets are private by default; this hop dials 127.0.0.1."""
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "1")


async def _drip_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Answer with headers then drip one byte just under the read timeout forever."""
    await reader.read(1)
    writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 1000000\r\n\r\n")
    await writer.drain()
    try:
        while True:
            writer.write(b"x")
            await writer.drain()
            await asyncio.sleep(_DRIP_INTERVAL)
    except OSError:
        pass  # the far side closed after the deadline; stop dripping


async def _quick_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """A prompt complete response."""
    await reader.read(1)
    writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nab")
    await writer.drain()


class _DeadlineSpy:
    """Records every end-to-end deadline the transport opens, then behaves exactly
    like ``asyncio.timeout``: the budget handed to the wrapper is the observable."""

    def __init__(self) -> None:
        self.budgets: list[float | None] = []
        # Captured before the patch lands: the module patch is global to asyncio.
        self._real = asyncio.timeout

    def timeout(self, delay: float | None) -> contextlib.AbstractAsyncContextManager:
        self.budgets.append(delay)
        return self._real(delay)


class _FrozenClock:
    """A monotonic-anchored clock that never advances: the budget is exact, not timed.

    Anchored to the real clock so the elapsed-ms arithmetic the shared transport
    module derives from ``started`` stays a sane non-negative value.
    """

    def __init__(self) -> None:
        self._now = time.monotonic()

    def __call__(self) -> float:
        return self._now


@pytest.mark.real_sleeps
class TestDripFeedEndToEndDeadline:
    """A drip feeder must not hold a hop past the end-to-end deadline."""

    async def _fetch(self, handler, *, clock=None) -> FetchResult:
        handler_tasks: list[asyncio.Task] = []

        async def tracked(reader, writer):
            task = asyncio.current_task()
            assert task is not None
            handler_tasks.append(task)
            try:
                await handler(reader, writer)
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass  # a peer reset surfaces here; the transport is closed

        server = await asyncio.start_server(tracked, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            request = FetchRequest(
                headers={"Host": "127.0.0.1"},
                url=canonical(f"http://127.0.0.1:{port}/"),
                timeout_seconds=_END_TO_END_SECONDS,
            )
            transport = HttpxTransport(clock=clock) if clock is not None else HttpxTransport()

            async def probe():
                return await transport.fetch(request, max_bytes=1 << 20)

            return await asyncio.wait_for(probe(), timeout=_WAIT_FOR_BOUND)
        finally:
            await http_client_pool.close_async_http_client()
            for task in handler_tasks:
                await task
            server.close()
            await server.wait_closed()

    async def test_drip_feed_fails_within_end_to_end_deadline(self, monkeypatch):
        """Drip stays under the read timeout; the hop still ends at the deadline.

        The hop opens one wrapper carrying the caller's own budget and raises; the
        frozen clock makes that budget exact, so no host speed enters the verdict.
        """
        spy = _DeadlineSpy()
        monkeypatch.setattr(httpx_transport.asyncio, "timeout", spy.timeout)
        with pytest.raises(TimeoutError):
            await self._fetch(_drip_handler, clock=_FrozenClock())
        assert spy.budgets == [_END_TO_END_SECONDS], (
            f"the hop's end-to-end deadline was not exactly the caller's budget: {spy.budgets}"
        )

    async def test_fast_response_returns_within_deadline(self):
        """A prompt response still completes normally (no false positive)."""
        result = await self._fetch(_quick_handler)
        assert result.status_code == 200

    async def test_handler_is_drained_and_writer_fully_closed(self):
        """The accepted handler finishes and its writer closes before fetch returns."""
        release = asyncio.Event()
        lifecycle: dict = {}

        async def gated_handler(reader, writer):
            lifecycle["task"] = asyncio.current_task()
            lifecycle["writer"] = writer
            await reader.read(1)
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 1000000\r\n\r\n")
            await writer.drain()
            try:
                while True:
                    writer.write(b"x")
                    await writer.drain()
                    await asyncio.sleep(_DRIP_INTERVAL)
            except OSError:
                pass
            lifecycle["parked"] = True
            lifecycle["cleaned"] = True
            await release.wait()

        async with TaskScope.process(
            registry=NamedRegistry("test:drip-drain", Count(1), Duration(_WAIT_FOR_BOUND)),
            grace=Grace(_WAIT_FOR_BOUND),
        ) as scope:
            handle = await scope.spawn(lambda: self._fetch(gated_handler))
            await await_until(lambda: lifecycle.get("parked", False), "handler parked on release")
            assert not handle.task.done(), "fetch returned while its handler was still active"
            release.set()
            # The fetch's TimeoutError can surface before the accepted handler sees
            # the peer close: gate on THAT task landing, never on a sibling's state.
            await asyncio.wait_for(lifecycle["task"], _WAIT_FOR_BOUND)
            with pytest.raises(TimeoutError):
                await handle.task
            assert lifecycle["task"].done(), "handler task left running after fetch"
            assert lifecycle["writer"].is_closing(), "accepted writer left open after fetch"

    async def test_pooled_client_is_closed_when_the_fetch_hop_is_cancelled(self):
        """The harness releases the pooled client through the public door on cancellation."""
        client = http_client_pool.get_async_http_client()
        with pytest.raises(TimeoutError):
            await self._fetch(_drip_handler)
        assert client.is_closed, "pooled async client left open after the fetch was cancelled"
