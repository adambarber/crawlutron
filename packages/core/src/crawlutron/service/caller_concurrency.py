"""Per-caller in-flight sync-crawl register.

At ``CRAWLUTRON_WORKERS > 1`` the sync count lives in a coordination table
shared by every worker process so one quota binds across all workers.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict, defaultdict
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from crawlutron.service.errors import QuotaRefusal
from crawlutron.storage.sync_slots import new_slot_id

__all__ = ["CallerConcurrencyTracker"]

# Soft cap on the cached zero-reference admit locks; live ownership references
# (from before lock acquisition through slot release) are never evicted (#665).
_SLOT_LOCK_CAP = 1024


@dataclass
class _SlotLockEntry:
    """One caller's admit lock plus its live ownership-reference count."""

    lock: asyncio.Lock
    references: int = 0


@dataclass(frozen=True)
class _BoundedState:
    """Snapshot of admit-lock cache size and live ownership references."""

    slot_locks: int
    referenced_slot_locks: int
    slot_references: int


class CallerConcurrencyTracker:
    """Per-caller in-flight sync count, released to zero on completion.

    Zero-reference admit locks are cached up to a soft cap; live admissions hold a
    reference until slot release, and durable slots span workers when configured.
    """

    def __init__(
        self,
        *,
        coordination_db_path: str | Path | None = None,
    ) -> None:
        self._in_flight: dict[str, int] = defaultdict(int)
        self._slot_locks: OrderedDict[str, _SlotLockEntry] = OrderedDict()
        self._held: dict[str, list[str]] = {}
        self._discards: set[asyncio.Task[bool]] = set()
        self._coord: CoordinationHandle | None = None
        if coordination_db_path is not None:
            self._coord = CoordinationHandle(coordination_db_path)

    @property
    def durable(self) -> bool:
        """True when slots are shared across workers, so the store's write decides."""
        return self._coord is not None

    async def reserve(
        self,
        caller_id: str,
        *,
        max_concurrency: int | None = None,
    ) -> None:
        """Reserve one sync slot; the coordination store enforces the quota."""
        if self._coord is None:
            self._in_flight[caller_id] += 1
            return
        if max_concurrency is None:
            raise ValueError("max_concurrency required when using coordination")
        slot_id = self._coord.new_slot_id(caller_id)
        coord = self._coord
        # Held before the durable write, so a cancellation can still name its row (#1964).
        self._held.setdefault(caller_id, []).append(slot_id)
        try:
            await coord.areserve(caller_id, max_concurrency, slot_id)
        except QuotaRefusal:
            # Refused before any row exists: the id is dead weight, drop it.
            self._forget(caller_id, slot_id)
            raise
        except BaseException:
            # A cancelled reserve may have written its row; the delete needs its own task (an await
            # here is re-cancelled, #1964) and a strong ref (the loop's set is weak), or the slot strands.
            discard = asyncio.ensure_future(self._discard(coord, caller_id, slot_id))
            self._discards.add(discard)
            discard.add_done_callback(self._discards.discard)
            raise

    async def _discard(self, coord: CoordinationHandle, caller_id: str, slot_id: str) -> bool:
        """Delete the row a cut-short reservation may have written, by its own id.

        True once the row is gone; False keeps the id held so a later release retries it.
        """
        try:
            await coord.arelease(caller_id, slot_id)
        except BaseException:
            # The durable row may still exist: the held id is the retry handle.
            return False
        self._forget(caller_id, slot_id)
        return True

    def _forget(self, caller_id: str, slot_id: str) -> None:
        """Drop a slot id this process no longer holds, and its emptied list (#2115)."""
        held = self._held.get(caller_id)
        if held is None:
            return
        if slot_id in held:
            held.remove(slot_id)
        if not held and self._held.get(caller_id) is held:
            del self._held[caller_id]

    async def release(self, caller_id: str) -> None:
        """Release one sync slot for ``caller_id``."""
        if self._coord is not None:
            await self._release_durable(self._coord, caller_id)
        else:
            self._release_in_memory(caller_id)

    async def _release_durable(self, coord: CoordinationHandle, caller_id: str) -> None:
        """Release one durable slot, keeping the id until its row is gone."""
        held = self._held.get(caller_id)
        if not held:
            return
        slot_id = held.pop()
        try:
            await coord.arelease(caller_id, slot_id)
        except BaseException:
            # Keep the id until the durable row is gone: a failed or cancelled
            # release retried must not strand the reservation (#1964).
            held.append(slot_id)
            raise
        # Delete only the entry this release emptied: a sibling release or a
        # reset may have removed it, and a new reservation may own it now (#2115).
        if not held and self._held.get(caller_id) is held:
            del self._held[caller_id]

    def _release_in_memory(self, caller_id: str) -> None:
        """Release one in-memory sync slot, dropping an emptied entry."""
        count = self._in_flight.get(caller_id, 0) - 1
        if count <= 0:
            self._in_flight.pop(caller_id, None)
        else:
            self._in_flight[caller_id] = count

    async def sync_in_flight(self, caller_id: str) -> int:
        """How many sync crawls ``caller_id`` currently has running (0 when none).

        The coordination read runs on the store executor, never on the event
        loop; callers await it.
        """
        if self._coord is not None:
            return await self._coord.acount_active(caller_id)
        return self._in_flight.get(caller_id, 0)

    @asynccontextmanager
    async def slot_admission(self, caller_id: str) -> AsyncGenerator[asyncio.Lock]:
        """Own ``caller_id``'s admit lock from before acquisition through slot release.

        Registers one reference before awaiting so active admissions, pending waiters,
        and fetched references stay un-evictable; keep this scope through ``release``.
        """
        entry = self._retain_slot_lock(caller_id)
        try:
            yield entry.lock
        finally:
            self._drop_slot_lock(caller_id, entry)

    def _retain_slot_lock(self, caller_id: str) -> _SlotLockEntry:
        existing = self._slot_locks.get(caller_id)
        if existing is not None:
            self._slot_locks.move_to_end(caller_id)
            existing.references += 1
            return existing
        entry = _SlotLockEntry(lock=asyncio.Lock(), references=1)
        self._slot_locks[caller_id] = entry
        self._trim_idle_slot_locks()
        return entry

    def _drop_slot_lock(self, caller_id: str, entry: _SlotLockEntry) -> None:
        entry.references -= 1
        if entry.references == 0 and self._slot_locks.get(caller_id) is entry:
            self._trim_idle_slot_locks()

    def _oldest_idle_caller(self) -> str | None:
        """The oldest caller whose admit lock has no live ownership reference."""
        for caller_id, entry in self._slot_locks.items():
            if entry.references == 0:
                return caller_id
        return None

    def _trim_idle_slot_locks(self) -> None:
        """Drop zero-reference admit locks oldest-first while the cache exceeds its cap."""
        while len(self._slot_locks) > _SLOT_LOCK_CAP:
            idle = self._oldest_idle_caller()
            if idle is None:
                break
            del self._slot_locks[idle]

    def bounded_state(self) -> _BoundedState:
        """Sizes of the bounded admit-lock cache and its live ownership records."""
        entries = self._slot_locks.values()
        return _BoundedState(
            slot_locks=len(self._slot_locks),
            referenced_slot_locks=sum(1 for entry in entries if entry.references),
            slot_references=sum(entry.references for entry in entries),
        )

    def reset(self) -> None:
        """Clear admit locks, in-flight counts, held slots between tests."""
        # Registered with process_state so reset_all_process_state() drops stale
        # reservations. Clearing admit locks avoids stale event-loop binding (#665).
        self._slot_locks.clear()
        self._in_flight.clear()
        self._held.clear()

    def has_state(self) -> bool:
        """Whether the tracker holds any in-process reservation right now."""
        return bool(self._in_flight or self._held or self._slot_locks)

    def close(self) -> None:
        """Close the coordination store connection."""
        if self._coord is not None:
            self._coord.close()


class CoordinationHandle:
    """Thin wrapper around a ``CoordinationSyncSlotsStore`` instance."""

    __slots__ = ("_store",)

    def __init__(self, db_path: str | Path) -> None:
        from crawlutron.storage.coordination_sync_slots import (
            CoordinationSyncSlotsStore,
        )

        self._store = CoordinationSyncSlotsStore(db_path)

    async def areserve(self, caller_id: str, max_concurrency: int, slot_id: str) -> str:
        """Reserve one slot at the current time; raises ``QuotaRefusal`` when full."""
        return await self._store.areserve(caller_id, max_concurrency, slot_id, time.time())

    def new_slot_id(self, caller_id: str) -> str:
        """Mint the id this process will hold across the durable write."""
        return new_slot_id(caller_id)

    async def arelease(self, caller_id: str, slot_id: str) -> None:
        """Release one reserved slot."""
        await self._store.arelease(caller_id, slot_id)

    def count_active(self, caller_id: str) -> int:
        """Non-stale reserved slots for ``caller_id``."""
        return self._store.count_active(caller_id, time.time())

    async def acount_active(self, caller_id: str) -> int:
        """Non-stale reserved slots for ``caller_id``, awaited off the loop."""
        return await self._store.acount_active(caller_id, time.time())

    def close(self) -> None:
        self._store.close()
