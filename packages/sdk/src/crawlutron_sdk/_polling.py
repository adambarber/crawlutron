"""Shared async polling helper for the SDK client's result waiters."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from ._deadline import Budget
from .errors import CrawlutronAcceptedError, CrawlutronTransportError
from .models import CrawlResponse


async def _poll_result(
    request_id: str,
    fetch: Callable[[float | None], Awaitable[CrawlResponse]],
    budget: Budget,
    poll_interval: float,
    timeout_factory: Callable[[str], CrawlutronTransportError],
    async_sleep: Callable[[float], Awaitable[None]],
) -> CrawlResponse:
    """Poll until a terminal result, spending no more than the budget allows."""
    while True:
        if budget.exhausted():
            raise timeout_factory(request_id)
        remaining = budget.remaining()
        try:
            if remaining is None:
                return await fetch(None)
            async with asyncio.timeout(remaining):
                return await fetch(remaining)
        except CrawlutronAcceptedError:
            pass
        except TimeoutError:
            raise timeout_factory(request_id) from None
        except CrawlutronTransportError:
            if not budget.exhausted():
                raise
            raise timeout_factory(request_id) from None
        await async_sleep(budget.cap(poll_interval))
