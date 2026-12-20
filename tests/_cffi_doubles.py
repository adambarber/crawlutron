"""cffi doubles: a recording session and a stream-shaped response.

Shared by the cffi visibility and streaming tests; the queue shape matches the production drain
(`_drain_capped_stream`), so a double that passes here keeps the drain contract honest.
"""

from __future__ import annotations

import asyncio

from curl_cffi.requests.models import STREAM_END

from tests._clocks import HANG_GUARD_SECONDS


class QueueDouble:
    """Yields scripted items then wedges on a never-set Event (fast-sleep safe)."""

    def __init__(self, items):
        self._items = list(items)
        self._wedge = asyncio.Event()
        self.drained = False

    async def get(self):
        if self._items:
            await asyncio.sleep(0)
            return self._items.pop(0)
        self.drained = True
        assert not self._wedge.is_set(), f"{self!r}: drained stream read past STREAM_END without a producer"
        await asyncio.wait_for(self._wedge.wait(), timeout=HANG_GUARD_SECONDS)


class RecordingSession:
    """Records each get()'s URL on the shared proxied session."""

    def __init__(self):
        self.calls: list[str] = []
        self.response = CffiResponseDouble([])
        self.closed = False

    async def close(self):
        self.closed = True

    async def get(self, url, **kwargs):
        self.calls.append(url)
        return self.response


class CffiResponseDouble:
    """The stream shape production drains: status, headers, queue, aclose."""

    def __init__(self, items, close_gate: asyncio.Event | None = None):
        self.status_code = 200
        self.headers: dict[str, str] = {}
        self.queue = QueueDouble(items)
        self._close_gate = close_gate
        self.closed = False

    async def aclose(self):
        # The real aclose joins astream_task; a gate models a producer that never ends.
        if self._close_gate is not None:
            await self._close_gate.wait()
        self.closed = True


def terminal_response() -> CffiResponseDouble:
    """A 200 whose stream ends immediately: the terminal-arm shape."""
    return CffiResponseDouble([STREAM_END])


__all__ = ["CffiResponseDouble", "QueueDouble", "RecordingSession", "terminal_response"]
