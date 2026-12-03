"""A shutdown cancelled mid-close keeps the client it never finished closing."""

from __future__ import annotations

import asyncio
import threading

from crawlutron.transport import pooled_clients as pc
from crawlutron_admit import Count, Duration, Grace, NamedRegistry, TaskScope


class _SlowClient:
    """A pooled client whose close hangs after announcing it started."""

    def __init__(self) -> None:
        self.hang = True
        self.closes = 0
        self.started = asyncio.Event()

    async def aclose(self) -> None:
        self.started.set()
        if self.hang:
            await asyncio.Event().wait()
        self.closes += 1

    async def close(self) -> None:
        await self.aclose()


def _is_closed(client: pc.PooledClient) -> bool:
    """The double's own close predicate: a counted close is a closed client."""
    return bool(getattr(client, "closes", 0))


def _singleton(client: _SlowClient) -> pc.LoopBoundPooledClient:
    """A pooled singleton whose one slot is this client, with no shared globals."""
    return pc.LoopBoundPooledClient(
        slot="_PROBE_SLOT",
        build=lambda settings: client,
        is_closed=_is_closed,
        lock=threading.Lock(),
        consults_settings=False,
        namespace={"_PROBE_SLOT": client},
    )


def _scope() -> TaskScope:
    """The designed lifecycle door: a lease-free scope for the shutdown's one task."""
    return TaskScope.process(
        registry=NamedRegistry(name="pooled", limit=Count(1), retry_after=Duration(0.1)),
        grace=Grace(0.1),
    )


async def _cancelled_shutdown(singleton: pc.LoopBoundPooledClient, client: _SlowClient) -> None:
    """Cancel a shutdown the moment its close announces it started."""
    async with _scope() as scope:
        handle = scope.spawn_now(singleton.shutdown)
        await client.started.wait()
        await scope.stop(handle, Grace(0.1))
    assert client.closes == 0, "the close finished; the cancel landed outside the close await"


async def test_a_cancelled_shutdown_keeps_the_client_it_did_not_close() -> None:
    """Kills mutant: clearing the slot before the await orphans the client."""
    client = _SlowClient()
    singleton = _singleton(client)
    try:
        await _cancelled_shutdown(singleton, client)
        assert client.closes == 0
        assert singleton.current is client, "the cancelled close dropped the client and its sockets"
    finally:
        singleton._set_current(None)


async def test_a_cancelled_queued_close_stays_tracked() -> None:
    """Kills mutant: popping the queue before the await loses the queued client."""
    client = _SlowClient()
    pc.PENDING_CLIENT_CLOSE.append(client)
    try:
        await _cancelled_shutdown(_singleton(_SlowClient()), client)
        assert pc.PENDING_CLIENT_CLOSE == [client], "the cancelled close lost the queued client"
    finally:
        pc.PENDING_CLIENT_CLOSE.clear()


async def test_a_second_shutdown_closes_the_cancelled_client_once() -> None:
    """A retried shutdown closes the survivor exactly once and then frees the slot."""
    client = _SlowClient()
    singleton = _singleton(client)
    try:
        await _cancelled_shutdown(singleton, client)
        client.hang = False
        await singleton.shutdown()
        assert client.closes == 1, "the retried shutdown double-closed or skipped the client"
        assert singleton.current is None, "the retried shutdown left the closed client installed"
    finally:
        singleton._set_current(None)
