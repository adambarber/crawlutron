"""Unit tests for :class:`crawlutron.service.caller_concurrency.CallerConcurrencyTracker`."""

from __future__ import annotations

import asyncio

import pytest

from crawlutron.service.caller_concurrency import CallerConcurrencyTracker


def _tracker_with_lock(caller: str = "test-caller"):
    """One tracker with a slot lock already fetched; shared setup for lock-identity tests."""
    tracker = CallerConcurrencyTracker()
    lock = tracker.slot_lock(caller)
    return tracker, caller, lock


class TestCallerConcurrencyTrackerLocks:
    """#665: per-caller slot locks persist for the tracker's lifetime. The admit path serializes
    count->insert through the caller's lock; a release must never evict it, or a concurrent admit that
    already fetched the lock ends up serialized against a DIFFERENT lock than the next admit.
    """

    async def test_lock_identity_is_stable_across_release_to_zero(self):
        tracker, caller, lock = _tracker_with_lock()
        await tracker.reserve(caller)
        await tracker.release(caller)
        assert tracker.slot_lock(caller) is lock

    async def test_release_to_zero_keeps_lock_identity(self):
        tracker, caller, lock = _tracker_with_lock()
        await tracker.reserve(caller)
        await tracker.reserve(caller)
        await tracker.release(caller)  # count drops to 1
        assert await tracker.sync_in_flight(caller) == 1
        await tracker.release(caller)  # count drops to 0: the eviction trigger
        assert await tracker.sync_in_flight(caller) == 0
        assert tracker.slot_lock(caller) is lock


class TestCallerConcurrencyTrackerRace:
    """Concurrency-tracker helper behaviors."""

    def test_slot_lock_is_shared_across_reserves(self):
        tracker = CallerConcurrencyTracker()
        caller = "test-caller"
        lock1 = tracker.slot_lock(caller)
        lock2 = tracker.slot_lock(caller)
        assert lock1 is lock2

    def test_eviction_races_concurrent_admit_window(self):
        """The #665 interleaving: admit B fetched the lock but has not entered
        it yet; caller A's release-to-zero evicts it; admit C then mints a
        second lock and admits concurrently with B -- the budget undercounts."""

        async def interleave() -> bool:
            tracker = CallerConcurrencyTracker()
            caller = "test-caller"
            tracker.slot_lock(caller)
            await tracker.reserve(caller)
            lock_b = tracker.slot_lock(caller)  # B's admit path fetched the lock
            # B is preempted before entering. A completes: release to zero.
            await tracker.release(caller)
            async with lock_b:  # B enters the (unregistered) lock: its admit window
                lock_c = tracker.slot_lock(caller)  # C arrives
                return lock_c is lock_b

        assert asyncio.run(interleave())


class TestCallerConcurrencyTrackerOffLoop:
    """``sync_in_flight`` is awaited from the loop and reads the store's count."""

    async def test_sync_in_flight_returns_store_count_awaited_from_loop(self, tmp_path):
        """Awaited off the loop: red before the conversion (it was a sync int), green after."""
        tracker = CallerConcurrencyTracker(coordination_db_path=str(tmp_path / "coord.db"))
        await tracker.reserve("key-a", max_concurrency=10)
        await tracker.reserve("key-a", max_concurrency=10)
        assert await tracker.sync_in_flight("key-a") == 2
        assert await tracker.sync_in_flight("key-b") == 0
        await tracker.release("key-a")
        assert await tracker.sync_in_flight("key-a") == 1


class TestCallerConcurrencyTrackerStrand:
    """A durable reservation is never forgotten before its row is released (#1964)."""

    async def test_a_failed_durable_release_keeps_the_slot_for_a_retry(self, tmp_path, monkeypatch):
        """A store failure must not lose the slot id: the retry releases the row."""
        from crawlutron.service.caller_concurrency import CoordinationHandle

        tracker = CallerConcurrencyTracker(coordination_db_path=str(tmp_path / "coord.db"))
        await tracker.reserve("key-a", max_concurrency=10)
        real = CoordinationHandle.arelease
        attempts = {"count": 0}

        async def flaky(self, caller_id, slot_id):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("store hiccup")
            await real(self, caller_id, slot_id)

        monkeypatch.setattr(CoordinationHandle, "arelease", flaky)
        with pytest.raises(RuntimeError):
            await tracker.release("key-a")
        await tracker.release("key-a")
        assert await tracker.sync_in_flight("key-a") == 0

    async def test_a_cancelled_durable_release_keeps_the_slot_for_a_retry(self, tmp_path, monkeypatch):
        """Cancellation mid-release must not strand the durable row."""
        from crawlutron.service.caller_concurrency import CoordinationHandle

        tracker = CallerConcurrencyTracker(coordination_db_path=str(tmp_path / "coord.db"))
        await tracker.reserve("key-a", max_concurrency=10)
        real = CoordinationHandle.arelease
        gate = asyncio.Event()

        async def blocked(self, caller_id, slot_id):
            await gate.wait()
            await real(self, caller_id, slot_id)

        monkeypatch.setattr(CoordinationHandle, "arelease", blocked)
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0):
                await tracker.release("key-a")
        gate.set()
        await tracker.release("key-a")
        assert await tracker.sync_in_flight("key-a") == 0

    async def test_releasing_the_last_durable_slot_leaves_no_empty_caller_entry(self, tmp_path):
        """An empty caller list is not held state; reset must stop believing it is."""
        tracker = CallerConcurrencyTracker(coordination_db_path=str(tmp_path / "coord.db"))
        await tracker.reserve("key-a", max_concurrency=4)
        await tracker.release("key-a")
        assert not tracker.has_state()
