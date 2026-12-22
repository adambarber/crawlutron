"""The counting admission gate and parse lease shared by the document offload door.

A timed-out parse releases its slot; its thread stays tracked as abandoned (capped at
one) and new admissions refuse while an abandoned thread is alive.
"""

from __future__ import annotations

import threading

from crawlutron.runtime.wake_signal import WakeSignal
from crawlutron_admit.seams import Signal

__all__ = ["ExtractionGate", "ParseLease"]

#: Explicit abandoned-thread cap: one timed-out parse thread may run with a released slot.
_ABANDONED_PARSE_ALLOWANCE = 1


class ExtractionGate:
    """Counting admission over parses, plus live and abandoned parse counts."""

    def __init__(self, capacity: int, *, signal: Signal | None = None) -> None:
        self._condition = threading.Condition()
        self._signal: Signal = signal if signal is not None else WakeSignal()
        self._capacity = capacity
        self._free = capacity
        self._in_flight = 0
        self._abandoned = 0

    def _abandoned_blocked(self) -> bool:
        """True while the abandoned-thread cap is reached; caller holds the condition."""
        return self._abandoned >= _ABANDONED_PARSE_ALLOWANCE

    def abandoned_blocks(self) -> bool:
        """True while an abandoned parse thread refuses new admissions."""
        with self._condition:
            return self._abandoned_blocked()

    def try_acquire(self) -> bool:
        """Take one slot if free and no abandoned thread blocks; ``False`` took nothing."""
        with self._condition:
            if self._free == 0 or self._abandoned_blocked():
                return False
            self._free -= 1
            return True

    def acquire_within(self, ceiling: float) -> bool:
        """Take one slot, giving up once ``ceiling`` seconds pass or abandoned blocks."""
        with self._condition:
            if self._abandoned_blocked():
                return False
            self._condition.wait_for(
                lambda: self._free > 0 or self._abandoned_blocked(),
                timeout=max(ceiling, 0.0),
            )
            if self._abandoned_blocked() or self._free == 0:
                return False
            self._free -= 1
            return True

    async def wait_for_change(self, timeout: float | None = None) -> bool:
        """Suspend until a gate transition wakes the signal or ``timeout`` elapses."""
        return await self._signal.wait(timeout)

    def release(self) -> None:
        """Return one slot, never more than the gate handed out."""
        with self._condition:
            self._free = min(self._capacity, self._free + 1)
            self._condition.notify()
        self._signal.set()

    def begin_parse(self) -> None:
        """Record one parse running on a worker thread."""
        with self._condition:
            self._in_flight += 1

    def end_parse(self) -> None:
        """Record one parse's thread reaching its end or its refusal."""
        with self._condition:
            self._in_flight = max(0, self._in_flight - 1)

    def begin_abandoned(self) -> bool:
        """Reserve one abandoned-thread slot; ``False`` means the explicit cap is reached."""
        with self._condition:
            if self._abandoned_blocked():
                return False
            self._abandoned += 1
            self._condition.notify_all()
        self._signal.set()
        return True

    def end_abandoned(self) -> None:
        """Release one abandoned-thread slot when its parse thread ends."""
        with self._condition:
            self._abandoned = max(0, self._abandoned - 1)
            self._condition.notify_all()
        self._signal.set()

    def in_flight(self) -> int:
        """Parses running now, whether or not their awaiter is still waiting."""
        with self._condition:
            return self._in_flight

    def has_state(self) -> bool:
        """Whether any slot is spent or any parse is live."""
        with self._condition:
            return self._free != self._capacity or self._in_flight > 0 or self._abandoned > 0

    def reset(self) -> None:
        """Drop counters between scenarios; a running thread may still end later."""
        with self._condition:
            self._free = self._capacity
            self._in_flight = 0
            self._abandoned = 0
            self._condition.notify_all()
        self._signal.set()
        self._signal.clear()


class ParseLease:
    """One parse worker's shared started, finished and abandoned state."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.lock = threading.Lock()
        self.abandoned = False
        self.finished = False
