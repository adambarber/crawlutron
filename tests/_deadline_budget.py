"""The asyncio.timeout spy shared by the transport deadline suites."""

from __future__ import annotations

import asyncio


class DeadlineSpy:
    """Records every end-to-end deadline opened, then delegates to asyncio.timeout."""

    def __init__(self) -> None:
        self.budgets: list[float | None] = []
        # Captured before the patch lands: the module patch is global to asyncio.
        self._real = asyncio.timeout

    def timeout(self, delay: float | None) -> asyncio.Timeout:
        self.budgets.append(delay)
        return self._real(delay)
