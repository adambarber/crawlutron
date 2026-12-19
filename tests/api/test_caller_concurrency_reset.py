"""Concurrency-tracker reset clears planted reservations between tests."""

import asyncio

import pytest

from crawlutron.models.caller_identity import CallerIdentity
from crawlutron.runtime import process_state
from crawlutron.service.caller_auth import Tracking, admit
from crawlutron.service.caller_concurrency import CallerConcurrencyTracker
from crawlutron.service.errors import QuotaRefusal

_SLOT_LOCK_CAP = 1024


async def _fill_cap(tracker: CallerConcurrencyTracker) -> None:
    for index in range(_SLOT_LOCK_CAP):
        async with tracker.slot_admission(f"idle-{index}"):
            pass


def _counts(tracker: CallerConcurrencyTracker) -> tuple[int, int, int]:
    snapshot = tracker.bounded_state()
    return snapshot.slot_locks, snapshot.slot_references, snapshot.referenced_slot_locks


async def test_reset_clears_planted_concurrency_reservation():
    """A reservation planted via the public door is cleared by reset_all_process_state."""
    tracker = CallerConcurrencyTracker()

    process_state.register("test-caller-concurrency-bite", tracker.reset, tracker.has_state)
    try:
        await tracker.reserve("", max_concurrency=4)
        assert await tracker.sync_in_flight("") > 0

        process_state.reset_all_process_state()

        assert await tracker.sync_in_flight("") == 0
    finally:
        process_state.unregister("test-caller-concurrency-bite")


async def test_concurrent_async_crawl_admission_releases_reservation():
    """Three concurrent admissions through admit() leave no in-process reservation."""
    tracker = CallerConcurrencyTracker()

    process_state.register("test-caller-concurrency-bite", tracker.reset, tracker.has_state)
    try:

        async def admit_one() -> str:
            from crawlutron.service.caller_auth import Tracking, admit, anonymous_caller

            async with admit(
                anonymous_caller(),
                0,
                tracking=Tracking(job_store=None, concurrency_tracker=tracker),
            ) as owner:
                return owner

        await asyncio.gather(*(admit_one() for _ in range(3)))

        assert await tracker.sync_in_flight("") == 0, "admission path left a reservation"
    finally:
        process_state.unregister("test-caller-concurrency-bite")


async def test_direct_slot_admission_exception_drops_reference():
    """Kills mutant ``slot_admission_cleanup_removal``: body raise drops the reference."""
    tracker = CallerConcurrencyTracker()
    with pytest.raises(RuntimeError):
        async with tracker.slot_admission("caller"):
            raise RuntimeError("body failed")
    assert _counts(tracker) == (1, 0, 0)


async def test_cap_filled_slot_admission_exception_drops_reference():
    """Kills mutant ``slot_admission_cleanup_removal``: cap overflow raise drops the reference."""
    tracker = CallerConcurrencyTracker()
    await _fill_cap(tracker)
    with pytest.raises(RuntimeError):
        async with tracker.slot_admission("overflow"):
            raise RuntimeError("body failed")
    assert _counts(tracker) == (_SLOT_LOCK_CAP, 0, 0)


async def test_admit_body_exception_releases_ownership_reference():
    """Kills mutant ``slot_admission_cleanup_removal``: admit body raise drops the reference."""
    tracker = CallerConcurrencyTracker()
    with pytest.raises(RuntimeError):
        async with admit(
            CallerIdentity(caller_id="admitted"),
            0,
            tracking=Tracking(concurrency_tracker=tracker),
        ):
            raise RuntimeError("door body failed")
    assert _counts(tracker) == (1, 0, 0)
    assert await tracker.sync_in_flight("admitted") == 0


async def test_admit_quota_refusal_releases_ownership_reference():
    """Kills mutant ``slot_admission_cleanup_removal``: QuotaRefusal drops its reference."""
    tracker = CallerConcurrencyTracker()
    caller = CallerIdentity(caller_id="limited", max_concurrency=1)
    async with admit(caller, 0, tracking=Tracking(concurrency_tracker=tracker)) as owner:
        assert owner == "limited"
        with pytest.raises(QuotaRefusal):
            async with admit(caller, 0, tracking=Tracking(concurrency_tracker=tracker)):
                pass
        assert _counts(tracker) == (1, 1, 1)
    assert _counts(tracker) == (1, 0, 0)
    assert await tracker.sync_in_flight("limited") == 0


__all__ = [
    "test_admit_body_exception_releases_ownership_reference",
    "test_admit_quota_refusal_releases_ownership_reference",
    "test_cap_filled_slot_admission_exception_drops_reference",
    "test_concurrent_async_crawl_admission_releases_reservation",
    "test_direct_slot_admission_exception_drops_reference",
    "test_reset_clears_planted_concurrency_reservation",
]
