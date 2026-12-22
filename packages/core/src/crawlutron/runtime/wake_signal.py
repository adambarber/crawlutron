"""Edge-triggered wake signal shared across threads and event loops."""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading


class WakeSignal:
    """Edge-triggered wake shared across event loops and threads.

    Each waiter owns a future bound to its own running loop; a set with no
    parked waiter remembers one pending wake for the next waiter.
    """

    def __init__(self) -> None:
        self._waiters: list[tuple[concurrent.futures.Future[bool], asyncio.AbstractEventLoop]] = []
        self._lock = threading.Lock()
        self._latched = False

    async def wait(self, timeout: float | None = None) -> bool:
        """Suspend until a set wakes this waiter or ``timeout`` elapses."""
        waiter: concurrent.futures.Future[bool] = concurrent.futures.Future()
        loop = asyncio.get_running_loop()
        entry = (waiter, loop)
        with self._lock:
            if self._latched:
                self._latched = False
                return True
            self._waiters.append(entry)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(waiter), timeout)
        except TimeoutError:
            return False
        finally:
            with self._lock:
                if entry in self._waiters:
                    self._waiters.remove(entry)

    def set(self) -> None:
        """Wake every parked waiter on its own loop, or latch one wake if none waits."""
        with self._lock:
            waiters = self._waiters[:]
            self._waiters.clear()
            if not waiters:
                self._latched = True
                return
        for waiter, loop in waiters:
            if loop.is_closed():
                continue
            if waiter.set_running_or_notify_cancel():
                waiter.set_result(True)

    def clear(self) -> None:
        """Drop a pending latched wake; parked waiters are left untouched."""
        with self._lock:
            if not self._waiters:
                self._latched = False
