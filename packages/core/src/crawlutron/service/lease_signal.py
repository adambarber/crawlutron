"""The shared stop signal both runners hand to execute_crawl and their lease keeper."""

from __future__ import annotations

import asyncio

from crawlutron.models.lost_reason import LostReason

__all__ = ["RunAbort"]


class RunAbort:
    """One event that stops in-flight work for shutdown or a typed lost claim.

    Shutdown keeps the claim's work pausable; a lost claim marks the reason so the
    runner abandons without absorbing or publishing the partial batch.
    """

    __slots__ = ("_event", "_lost_reason", "_shutdown")

    def __init__(self) -> None:
        self._event = asyncio.Event()
        self._lost_reason: LostReason | None = None
        self._shutdown = False

    @property
    def event(self) -> asyncio.Event:
        """The stop event given to execute_crawl and the lease keeper."""
        return self._event

    @property
    def lost_reason(self) -> LostReason | None:
        """The typed cause when the claim was lost, else None."""
        return self._lost_reason

    @property
    def lost(self) -> bool:
        """Whether a lost claim set this signal."""
        return self._lost_reason is not None

    @property
    def shutdown(self) -> bool:
        """Whether service shutdown set this signal."""
        return self._shutdown

    def mark_shutdown(self) -> None:
        """Stop in-flight work for shutdown without declaring the claim lost."""
        self._shutdown = True
        self._event.set()

    def mark_lost(self, reason: LostReason) -> None:
        """Stop in-flight work for a lost claim, keeping the first typed reason."""
        if self._lost_reason is None:
            self._lost_reason = reason
        self._event.set()

    async def bind_shutdown(self, shutdown_event: asyncio.Event) -> None:
        """Forward a shutdown event into this shared signal until it fires."""
        await shutdown_event.wait()
        self.mark_shutdown()
