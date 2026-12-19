"""Unit tests for :class:`crawlutron.service.caller_concurrency.CallerConcurrencyTracker`."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import AsyncExitStack, closing
from pathlib import Path

import pytest

from crawlutron.service.caller_concurrency import CallerConcurrencyTracker

_SLOT_LOCK_CAP = 1024


async def _fill_cap(tracker: CallerConcurrencyTracker, prefix: str) -> None:
    for index in range(_SLOT_LOCK_CAP):
        async with tracker.slot_admission(f"{prefix}-{index}"):
            pass


def _state(tracker: CallerConcurrencyTracker) -> tuple[int, int, int]:
    state = tracker.bounded_state()
    return state.slot_locks, state.referenced_slot_locks, state.slot_references


async def _lock_identity_after(reserves: int, releases: int) -> bool:
    tracker, caller = CallerConcurrencyTracker(), "test-caller"
    async with tracker.slot_admission(caller) as lock:
        for _ in range(reserves):
            await tracker.reserve(caller)
        for _ in range(releases):
            await tracker.release(caller)
        assert await tracker.sync_in_flight(caller) == reserves - releases
    async with tracker.slot_admission(caller) as again:
        return again is lock


class TestCallerConcurrencyTrackerLocks:
    """#665: an admission owns its caller lock from before acquisition through release."""

    async def test_lock_identity_is_stable_across_release_to_zero(self):
        assert await _lock_identity_after(1, 1)

    async def test_release_to_zero_keeps_lock_identity(self):
        assert await _lock_identity_after(2, 1)
        assert await _lock_identity_after(2, 2)


class TestCallerConcurrencyTrackerRace:
    """Concurrency-tracker helper behaviors."""

    async def test_slot_lock_is_shared_across_reserves(self):
        """Kills mutant ``slot_reference_not_incremented``: nested scopes hold two refs."""
        tracker = CallerConcurrencyTracker()
        caller = "test-caller"
        async with tracker.slot_admission(caller) as lock1:
            async with tracker.slot_admission(caller) as lock2:
                assert lock1 is lock2
                assert tracker.bounded_state().slot_references == 2

    async def test_eviction_races_concurrent_admit_window(self):
        """Pins #665 identity: B fetched the lock without entering it; A releases to zero;

        C must receive B's lock, never a second mutex that double-admits the caller.
        """
        tracker = CallerConcurrencyTracker()
        caller = "test-caller"
        async with tracker.slot_admission(caller) as lock_b:
            await tracker.reserve(caller)
            await tracker.release(caller)
            async with tracker.slot_admission(caller) as lock_c:
                assert lock_c is lock_b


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


async def _reserved_tracker(tmp_path: Path) -> CallerConcurrencyTracker:
    tracker = CallerConcurrencyTracker(coordination_db_path=str(tmp_path / "coord.db"))
    await tracker.reserve("key-a", max_concurrency=10)
    return tracker


def _break_sync_slot_delete(db_path: Path) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "CREATE TRIGGER fail_sync_slot_delete BEFORE DELETE ON coordination_sync_slots "
            "BEGIN SELECT RAISE(ABORT, 'store failure'); END"
        )
        conn.commit()


def _heal_sync_slot_delete(db_path: Path) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DROP TRIGGER fail_sync_slot_delete")
        conn.commit()


async def _write_locked_tracker(tmp_path: Path) -> tuple[CallerConcurrencyTracker, sqlite3.Connection]:
    tracker = await _reserved_tracker(tmp_path)
    write_lock = sqlite3.connect(tmp_path / "coord.db")
    write_lock.execute("BEGIN IMMEDIATE")
    return tracker, write_lock


class TestCallerConcurrencyTrackerStrand:
    """A durable reservation is never forgotten before its row is released (#1964)."""

    async def test_a_failed_durable_release_keeps_the_slot_for_a_retry(self, tmp_path):
        """A trigger-failed store delete keeps the slot id: the retry releases the row."""
        db = tmp_path / "coord.db"
        tracker = await _reserved_tracker(tmp_path)
        _break_sync_slot_delete(db)
        try:
            with pytest.raises(sqlite3.Error):
                await tracker.release("key-a")
            assert tracker.has_state()
            _heal_sync_slot_delete(db)
            await tracker.release("key-a")
            assert await tracker.sync_in_flight("key-a") == 0
        finally:
            tracker.close()

    async def test_a_cancelled_durable_release_keeps_the_slot_for_a_retry(self, tmp_path):
        """Cancellation mid-release keeps the slot id: the retry releases the row."""
        tracker = await _reserved_tracker(tmp_path)
        try:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0):
                    await tracker.release("key-a")
            assert tracker.has_state()
            await tracker.release("key-a")
            assert await tracker.sync_in_flight("key-a") == 0
        finally:
            tracker.close()

    async def test_releasing_the_last_durable_slot_leaves_no_empty_caller_entry(self, tmp_path):
        """An empty caller list is not held state; kills ``slot_durable_release_early_return``."""
        tracker = CallerConcurrencyTracker(coordination_db_path=str(tmp_path / "coord.db"))
        await tracker.reserve("key-a", max_concurrency=4)
        await tracker.release("key-a")
        assert not tracker.has_state()

    async def test_durable_release_with_no_held_slot_is_a_no_op(self, tmp_path):
        """Kills ``durable_release_missing_no_held_guard``: an empty held lookup is a no-op."""
        tracker = CallerConcurrencyTracker(coordination_db_path=str(tmp_path / "coord.db"))
        try:
            await tracker.release("key-a")
            assert tracker.bounded_state().slot_references == 0
            assert not tracker.has_state()
        finally:
            tracker.close()


class TestCallerConcurrencyTrackerSharedEntry:
    """One held-slot list is shared by every concurrent release of a caller, so a
    release may only delete the entry it emptied -- by identity, never by key (#2115).
    """

    async def test_concurrent_releases_of_one_caller_never_double_delete(self, tmp_path):
        """Pins the shared-entry del guard: the second resumer never deletes a gone entry."""
        tracker = await _reserved_tracker(tmp_path)
        tracker.reset()
        await tracker.reserve("", max_concurrency=10)
        await tracker.reserve("", max_concurrency=10)
        outcomes = await asyncio.gather(tracker.release(""), tracker.release(""), return_exceptions=True)
        assert all(outcome is None for outcome in outcomes), outcomes
        assert await tracker.sync_in_flight("") == 0
        tracker.close()

    async def test_a_release_never_deletes_an_entry_a_new_admit_recreated(self, tmp_path):
        """Pins identity cleanup: deleting by key would drop the recreated caller entry."""
        tracker, write_lock = await _write_locked_tracker(tmp_path)
        closed = False

        async def reset_then_admit():
            nonlocal closed
            await asyncio.sleep(0)
            tracker.reset()

            async def unlock():
                nonlocal closed
                await asyncio.sleep(0)
                write_lock.close()
                closed = True

            await asyncio.gather(tracker.reserve("key-a", max_concurrency=10), unlock())

        try:
            await asyncio.gather(tracker.release("key-a"), reset_then_admit())
            assert tracker.has_state(), "the release deleted an entry a new admit owns"
            assert await tracker.sync_in_flight("key-a") == 1
        finally:
            if not closed:
                write_lock.close()
            tracker.close()

    async def test_a_release_resuming_after_reset_is_a_named_no_op(self, tmp_path):
        """Pins the cross-reset no-op: reset owns the entry, release owns its slot."""
        tracker, write_lock = await _write_locked_tracker(tmp_path)
        closed = False

        async def reset_during_release():
            nonlocal closed
            await asyncio.sleep(0)
            tracker.reset()
            await asyncio.sleep(0)
            write_lock.close()
            closed = True

        try:
            await asyncio.gather(tracker.release("key-a"), reset_during_release())
            assert not tracker.has_state()
        finally:
            if not closed:
                write_lock.close()
            tracker.close()

    async def test_a_second_release_still_releases_the_remaining_slot(self, tmp_path):
        """Pins non-empty entry survival: the remaining slot id survives one release."""
        tracker = CallerConcurrencyTracker(coordination_db_path=str(tmp_path / "coord.db"))
        await tracker.reserve("key-a", max_concurrency=4)
        await tracker.reserve("key-a", max_concurrency=4)
        await tracker.release("key-a")
        assert await tracker.sync_in_flight("key-a") == 1
        await tracker.release("key-a")
        assert await tracker.sync_in_flight("key-a") == 0
        assert not tracker.has_state()


class TestCallerConcurrencyTrackerSlotLockBounds:
    """The admit-lock cache is bounded and evicts only zero-reference entries."""

    async def test_idle_slot_locks_plateau_at_cap_and_evict_oldest(self):
        """Kills mutants ``slot_no_cap`` and ``slot_clear_all_at_cap``."""
        tracker = CallerConcurrencyTracker()
        async with tracker.slot_admission("idle-0") as first:
            pass
        latest = first
        for index in range(1, _SLOT_LOCK_CAP + 1):
            async with tracker.slot_admission(f"idle-{index}") as lock:
                latest = lock
        assert _state(tracker) == (_SLOT_LOCK_CAP, 0, 0)
        async with tracker.slot_admission(f"idle-{_SLOT_LOCK_CAP}") as kept:
            assert kept is latest
        async with tracker.slot_admission("idle-0") as replaced:
            assert replaced is not first
        assert tracker.has_state()

    async def test_slot_lock_lookup_refreshes_lru_before_eviction(self):
        """Kills mutants ``slot_no_lru_touch`` and ``slot_lru_moves_to_front``."""
        tracker = CallerConcurrencyTracker()
        async with tracker.slot_admission("lru-0") as touched:
            pass
        for index in range(1, _SLOT_LOCK_CAP):
            async with tracker.slot_admission(f"lru-{index}"):
                pass
        async with tracker.slot_admission("lru-0") as same:
            assert same is touched
        async with tracker.slot_admission("lru-fresh"):
            pass
        assert tracker.bounded_state().slot_locks == _SLOT_LOCK_CAP
        async with tracker.slot_admission("lru-0") as still_touched:
            assert still_touched is touched

    async def test_fetched_lock_reference_survives_cap_flood(self):
        """Kills mutants ``slot_evict_reserved`` and ``slot_new_entry_unreferenced``."""
        tracker = CallerConcurrencyTracker()
        async with tracker.slot_admission("fetched") as fetched:
            for index in range(_SLOT_LOCK_CAP - 1):
                async with tracker.slot_admission(f"idle-{index}"):
                    pass
            assert _state(tracker) == (_SLOT_LOCK_CAP, 1, 1)
            for index in range(_SLOT_LOCK_CAP):
                async with tracker.slot_admission(f"flood-{index}"):
                    pass
            assert tracker.bounded_state().slot_locks == _SLOT_LOCK_CAP
            async with tracker.slot_admission("fetched") as same:
                assert same is fetched

    async def test_pending_waiter_reference_survives_cap_flood(self):
        """Kills mutant ``slot_evict_active_locked``: a referenced pending waiter survives."""
        tracker = CallerConcurrencyTracker()
        async with tracker.slot_admission("waiter"):
            pass
        for index in range(_SLOT_LOCK_CAP - 1):
            async with tracker.slot_admission(f"idle-{index}"):
                pass
        async with tracker.slot_admission("waiter") as lock_holder:
            await lock_holder.acquire()
            try:
                entered = asyncio.Event()
                waiters: list[asyncio.Lock] = []

                async def pending() -> None:
                    async with tracker.slot_admission("waiter") as lock_wait:
                        waiters.append(lock_wait)
                        entered.set()
                        async with lock_wait:
                            waiters.append(lock_wait)

                async def flood_while_pending() -> None:
                    await entered.wait()
                    await asyncio.sleep(0)
                    for index in range(_SLOT_LOCK_CAP - 1):
                        async with tracker.slot_admission(f"touch-{index}"):
                            pass
                    for index in range(_SLOT_LOCK_CAP):
                        async with tracker.slot_admission(f"flood-{index}"):
                            pass
                    assert waiters[0] is lock_holder
                    async with tracker.slot_admission("waiter") as same:
                        assert same is lock_holder
                    lock_holder.release()

                await asyncio.gather(pending(), flood_while_pending())
                assert len(waiters) == 2
                assert tracker.bounded_state().slot_locks <= _SLOT_LOCK_CAP
            finally:
                if lock_holder.locked():
                    lock_holder.release()

    async def test_cap_sized_665_interleave_keeps_one_lock_identity(self):
        """Kills mutant ``slot_evict_reserved``: cap eviction cannot drop a fetched lock."""
        tracker = CallerConcurrencyTracker()
        async with tracker.slot_admission("contended") as lock_b:
            for index in range(_SLOT_LOCK_CAP - 1):
                async with tracker.slot_admission(f"idle-{index}"):
                    pass
            assert tracker.bounded_state().slot_locks == _SLOT_LOCK_CAP
            for index in range(_SLOT_LOCK_CAP):
                async with tracker.slot_admission(f"flood-{index}"):
                    pass
            async with tracker.slot_admission("contended") as lock_c:
                assert lock_c is lock_b
                order: list[str] = []

                async def contender() -> None:
                    async with lock_c:
                        order.append("c")

                async def holder_side() -> None:
                    async with lock_b:
                        await asyncio.sleep(0)
                        order.append("b")

                await asyncio.gather(holder_side(), contender())
                assert order == ["b", "c"]

    async def test_all_active_trim_keeps_references_and_returns_to_cap(self):
        """Kills mutants ``slot_no_release_trim`` and ``slot_evict_active_locked``."""
        tracker = CallerConcurrencyTracker()
        locks: list[asyncio.Lock] = []
        async with AsyncExitStack() as stack:
            for index in range(_SLOT_LOCK_CAP):
                lock = await stack.enter_async_context(tracker.slot_admission(f"active-{index}"))
                locks.append(lock)
            assert _state(tracker) == (_SLOT_LOCK_CAP, _SLOT_LOCK_CAP, _SLOT_LOCK_CAP)
            async with tracker.slot_admission("overflow") as overflow:
                assert overflow is not None
                assert _state(tracker) == (_SLOT_LOCK_CAP + 1, _SLOT_LOCK_CAP + 1, _SLOT_LOCK_CAP + 1)
                async with tracker.slot_admission("active-0") as again:
                    assert again is locks[0]
            assert _state(tracker) == (_SLOT_LOCK_CAP, _SLOT_LOCK_CAP, _SLOT_LOCK_CAP)

    async def test_active_locked_and_reserved_locks_survive_idle_flood(self):
        """Kills mutant ``slot_evict_active_locked``: a locked reserved lock survives flood."""
        tracker = CallerConcurrencyTracker()
        async with tracker.slot_admission("active-locked") as locked:
            async with locked:
                await tracker.reserve("active-locked")
                try:
                    for index in range(_SLOT_LOCK_CAP + 76):
                        async with tracker.slot_admission(f"flood-{index}"):
                            pass
                    async with tracker.slot_admission("active-locked") as again:
                        assert again is locked
                    assert await tracker.sync_in_flight("active-locked") == 1
                    assert tracker.bounded_state().slot_locks <= _SLOT_LOCK_CAP
                finally:
                    await tracker.release("active-locked")

    async def test_durable_reserved_lock_survives_idle_flood(self, tmp_path):
        """Kills mutant ``slot_evict_active_locked``: a durable caller's lock survives flood."""
        tracker = CallerConcurrencyTracker(coordination_db_path=str(tmp_path / "coord.db"))
        try:
            async with tracker.slot_admission("durable-caller") as lock:
                await tracker.reserve("durable-caller", max_concurrency=4)
                try:
                    for index in range(_SLOT_LOCK_CAP + 76):
                        async with tracker.slot_admission(f"durable-flood-{index}"):
                            pass
                    async with tracker.slot_admission("durable-caller") as again:
                        assert again is lock
                    assert tracker.bounded_state().slot_locks <= _SLOT_LOCK_CAP
                finally:
                    await tracker.release("durable-caller")
        finally:
            tracker.close()

    async def test_reset_during_scope_drops_old_entry_without_touching_new(self):
        """Kills ``slot_drop_deletes_by_key_after_reset``: old scope cannot delete new entry."""
        tracker = CallerConcurrencyTracker()
        async with tracker.slot_admission("caller") as old:
            tracker.reset()
            async with tracker.slot_admission("caller") as new:
                assert new is not old
            assert tracker.bounded_state().slot_locks == 1
        assert tracker.bounded_state().slot_locks == 1


class TestCallerConcurrencyTrackerAdmission:
    """The production admit door owns the caller lock through slot release."""

    async def test_admit_keeps_ownership_reference_through_slot_release(self):
        """Kills ``admit_exits_ownership_before_release`` and ``admit_drops_ownership_before_slot_release``.

        A real tracker subclass records bounded_state at ``release`` entry: the
        ownership reference is live (1) until after slot release.
        """
        from crawlutron.models.caller_identity import CallerIdentity
        from crawlutron.service.caller_auth import Tracking, admit

        class ObservingTracker(CallerConcurrencyTracker):
            def __init__(self) -> None:
                super().__init__()
                self.during_release: tuple[int, int, int] | None = None

            async def release(self, caller_id: str) -> None:
                self.during_release = _state(self)
                await super().release(caller_id)

        tracker = ObservingTracker()
        await _fill_cap(tracker, "idle")
        async with admit(
            CallerIdentity(caller_id="admitted"),
            0,
            tracking=Tracking(concurrency_tracker=tracker),
        ) as owner:
            assert owner == "admitted"
            assert _state(tracker) == (_SLOT_LOCK_CAP, 1, 1)
            assert await tracker.sync_in_flight("admitted") == 1
        assert tracker.during_release == (_SLOT_LOCK_CAP, 1, 1)
        assert _state(tracker) == (_SLOT_LOCK_CAP, 0, 0)
        assert await tracker.sync_in_flight("admitted") == 0
