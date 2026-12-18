"""Reusable deferred-close doubles and loop drivers shared by runtime and transport rows."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Protocol


class Started(Protocol):
    """A close double that exposes a cross-thread started hand-off."""

    started: threading.Event


class ClosingResource:
    """A resource whose aclose appends a completion marker."""

    def __init__(self) -> None:
        self.events: list[str] = []

    async def aclose(self) -> None:
        self.events.append("closed")


class WedgedClose:
    """A close waiting on its gate until cancelled or explicitly released."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = asyncio.Event()
        self.cancelled = False
        self.task: asyncio.Task[None] | None = None

    async def aclose(self) -> None:
        self.started.set()
        self.task = asyncio.current_task()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class StubbornClose(WedgedClose):
    """A close that ignores a bounded number of cancels before giving up."""

    def __init__(self, *, max_cancels: int = 2) -> None:
        super().__init__()
        self.finished = False
        self.cancellations = 0
        self._max_cancels = max_cancels

    async def aclose(self) -> None:
        self.task = asyncio.current_task()
        self.started.set()
        while not self.release.is_set():
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancellations += 1
                self.cancelled = True
                if self.cancellations > self._max_cancels:
                    raise
                continue
        self.finished = True


def close_loop_with_events(loop: asyncio.AbstractEventLoop) -> list[dict[str, object]]:
    """Install a loop exception-event collector, close the loop, return the events."""
    events: list[dict[str, object]] = []
    loop.set_exception_handler(lambda _loop, context: events.append(context))
    loop.close()
    return events


def start_on_idle_loop(schedule: Callable[[], None], resource: Started) -> asyncio.AbstractEventLoop:
    """Schedule one close on a fresh idle loop and stop once it has started."""
    loop = asyncio.new_event_loop()

    async def _start() -> None:
        schedule()
        while not resource.started.is_set():
            await asyncio.sleep(0)

    loop.run_until_complete(_start())
    return loop


def run_under_running_loop(action: Callable[[], None]) -> None:
    """Call an action from inside a fresh running loop on this thread."""
    loop = asyncio.new_event_loop()

    async def _invoke() -> None:
        action()

    try:
        loop.run_until_complete(_invoke())
    finally:
        loop.close()
