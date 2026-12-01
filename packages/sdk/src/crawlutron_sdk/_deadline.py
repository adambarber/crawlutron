"""A caller's budget bound once to a monotonic deadline, plus its timing seam."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable


class Timing:
    """The clock and the two sleepers a client waits through.

    Defaults resolve at call time so the suite's sleep dispatcher stays in
    force; tests inject a fake clock and fake sleepers instead of wall waits.
    """

    def __init__(
        self,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        async_sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._async_sleep = async_sleep

    def clock(self) -> float:
        """The monotonic reading a client budgets against."""
        return self._clock() if self._clock is not None else time.monotonic()

    def sleep(self, delay: float) -> None:
        """Sleep on the caller's thread for ``delay`` seconds."""
        if self._sleep is not None:
            self._sleep(delay)
            return
        time.sleep(delay)

    async def async_sleep(self, delay: float) -> None:
        """Await ``delay`` seconds without blocking the loop."""
        if self._async_sleep is not None:
            await self._async_sleep(delay)
            return
        await asyncio.sleep(delay)


class Budget:
    """A caller's ``max_wait`` bound once to a monotonic deadline.

    A budget is a deadline, not a loop guard: every fetch and sleep is clamped
    to :meth:`remaining`, so the caller's wall time cannot exceed what it asked.
    """

    def __init__(self, max_wait: float | None, timing: Timing) -> None:
        self.max_wait = max_wait
        self._timing = timing
        self._deadline = None if max_wait is None else timing.clock() + max_wait

    def remaining(self) -> float | None:
        """Seconds left before the deadline; ``None`` when no budget was set."""
        if self._deadline is None:
            return None
        return self._deadline - self._timing.clock()

    def exhausted(self) -> bool:
        """Whether the budget is spent, so the next wait must refuse."""
        remaining = self.remaining()
        return remaining is not None and remaining <= 0

    def cap(self, wait: float) -> float:
        """Clamp one wait to the remaining budget."""
        remaining = self.remaining()
        if remaining is None:
            return wait
        return max(0.0, min(wait, remaining))
