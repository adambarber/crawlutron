"""A queued document resolves: a worker that never started is the saturated gate's refusal.

The gate admits by slots while the pool runs parses, so a caller that hands its slot back
while its parse still runs admits more documents than the pool has workers."""

from __future__ import annotations

import asyncio
import threading
import types
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest

from crawlutron.runtime.resource_budget import document_extraction_concurrency
from crawlutron.transport import extraction_offload as offload_mod
from crawlutron.transport.extraction_offload import (
    EXTRACTION_ADMISSION_FLAG,
    EXTRACTION_DEADLINE_FLAG,
    DocumentSlot,
    extract_off_loop,
    extract_off_loop_sync,
)
from crawlutron_extract import Extraction, Quality
from tests._clocks import await_until, lag_clock
from tests._extract_admission_harness import (
    BREACHED_DEADLINE,
    await_extraction_quiescence,
    extraction_is_quiescent,
    finish,
)
from tests._extract_stubs import STUB_CEILING_SECONDS

#: A held body parks its worker; the queued body is the one the pool never starts.
_HELD = b"%PDF-1.4 held"
_QUEUED = b"%PDF-1.4 queued"

#: A slot budget long enough that only a caller's own deadline can expire during a test.
_WORKER_BUDGET = 30.0


@pytest.fixture(autouse=True)
def assert_no_leaked_extraction_at_entry():
    """A leaked parse from an earlier test fails here by name, never silently."""
    assert extraction_is_quiescent(), "a previous test left an admission slot spent into this one"
    yield


def _hold_held_bodies(release: threading.Event) -> Callable[..., Extraction]:
    """A parse that parks the held body's worker and answers any other body at once."""

    def parse(
        payload: bytes,
        content_type: str,
        *,
        url: str | None = None,
        limits: object | None = None,
        selectors: object | None = None,
    ) -> Extraction:
        if payload == _HELD:
            assert release.wait(STUB_CEILING_SECONDS), "a held parse was never released by the test"
        return Extraction(text="parsed", quality=Quality.MEDIUM)

    return parse


async def _reserve_every_slot() -> list[DocumentSlot]:
    """Every admission slot, taken before any parse runs, so the gate reads full."""
    capacity = document_extraction_concurrency()
    slots: list[DocumentSlot] = []
    for _ in range(capacity):
        slot = await offload_mod.reserve_document_slot(_WORKER_BUDGET)
        assert slot is not None, "the gate refused a slot before any parse was submitted"
        slots.append(slot)
    return slots


def _held_parses(slots: list[DocumentSlot]):
    """Submit one held parse per slot: each slot is the admission already granted."""
    return asyncio.gather(*[extract_off_loop(_HELD, "application/pdf", slot=slot) for slot in slots])


async def _await_every_worker_busy(busy: int) -> None:
    """Wait until the pool's every worker is inside a parse."""
    await await_until(
        lambda: offload_mod.document_extraction_in_flight() == busy,
        f"the held parses never took all {busy} worker threads",
    )


async def _release_and_drain(release: threading.Event, held) -> None:
    """Release the held parses, then wait for the gate to read quiet."""
    release.set()
    await finish(held, "the held parses")
    await await_extraction_quiescence("the held parses never refunded their admission slots")


@asynccontextmanager
async def _admitted_parse_slots(*, hold_all: bool):
    """Reserve every slot with held parses, releasing them and draining on exit."""
    release = threading.Event()
    with patch("crawlutron_extract.extract", _hold_held_bodies(release)):
        slots = await _reserve_every_slot()
        held = _held_parses(slots if hold_all else slots[:-1])
        try:
            yield release, slots, held
        finally:
            await _release_and_drain(release, held)


async def test_a_queued_document_resolves_as_an_admission_refusal(caplog):
    """A submission the pool never starts resolves, naming the saturated gate."""
    async with _admitted_parse_slots(hold_all=True) as (_release, slots, _held):
        await _await_every_worker_busy(len(slots))
        # The pre-fix caller shape: its slot comes back while its parse still runs,
        # so the gate admits more documents than the pool has workers.
        for slot in slots:
            slot.release()
        queued = await finish(
            extract_off_loop(_QUEUED, "application/pdf", deadline_seconds=BREACHED_DEADLINE),
            "the queued document",
        )
    assert queued.quality is Quality.FAILED, "a document whose parse never ran read as parsed"
    assert queued.flags == [EXTRACTION_ADMISSION_FLAG], (
        f"a queued document named the wrong refusal: {queued.flags!r}"
    )
    assert queued.metadata["refusal"] == EXTRACTION_ADMISSION_FLAG, (
        "the refusal metadata disagreed with the flag it reported"
    )
    assert "a queued document never reached its parse" in caplog.text, (
        "the queued refusal was silent: the branch's own log line never ran"
    )


async def test_one_free_worker_parses_the_same_submission_instead_of_refusing():
    """The boundary row: the same over-admission with one free worker completes."""
    async with _admitted_parse_slots(hold_all=False) as (_release, slots, _held):
        await _await_every_worker_busy(len(slots) - 1)
        for slot in slots:
            slot.release()
        parsed = await finish(
            extract_off_loop(_QUEUED, "application/pdf", deadline_seconds=BREACHED_DEADLINE),
            "the queued document of the boundary row",
        )
    assert parsed.text == "parsed", "a submission with a free worker never reached its parse"
    assert not parsed.flags, f"a submission with a free worker carried a refusal: {parsed.flags!r}"


async def test_a_parse_that_starts_and_completes_is_never_a_refusal():
    """The quiet control: the ordinary path never takes the queued branch."""
    release = threading.Event()
    with patch("crawlutron_extract.extract", _hold_held_bodies(release)):
        parsed = await finish(
            extract_off_loop(b"%PDF-1.4 ordinary", "application/pdf", deadline_seconds=STUB_CEILING_SECONDS),
            "the ordinary parse",
        )
    assert parsed.text == "parsed", "the ordinary parse returned no text"
    assert not parsed.flags, f"the ordinary path carried a refusal flag: {parsed.flags!r}"


async def test_a_started_but_stalled_parse_is_a_deadline_breach():
    """The signal's other side: a parse that reached its body breached the deadline."""
    release = threading.Event()
    with patch("crawlutron_extract.extract", _hold_held_bodies(release)):
        try:
            breached = await finish(
                extract_off_loop(_HELD, "application/pdf", deadline_seconds=BREACHED_DEADLINE),
                "the breaching parse",
            )
        finally:
            release.set()
            await await_extraction_quiescence("the breached parse never refunded its admission slot")
    assert breached.quality is Quality.FAILED, "a breached parse read as extracted text"
    assert breached.flags == [EXTRACTION_DEADLINE_FLAG], (
        f"a started parse named the queued refusal: {breached.flags!r}"
    )


def _refuse_every_submission(monkeypatch) -> None:
    """Make every thread pool refuse work, the way a shut-down pool does."""

    def refuse(_self, *_args: object, **_kwargs: object):
        raise RuntimeError("the pool refused the work")

    monkeypatch.setattr(ThreadPoolExecutor, "submit", refuse)


async def test_a_slot_whose_budget_expired_at_admission_refuses_and_refunds(caplog):
    """An admission that used the whole budget starts no parse: it refunds and names itself."""
    slot = await offload_mod.reserve_document_slot(0.0)
    assert slot is not None, "a free gate refused a reservation that asked for no wait"
    refused = await extract_off_loop(_QUEUED, "application/pdf", slot=slot)
    assert refused.quality is Quality.FAILED, "a budget-spent admission read as parsed text"
    assert refused.flags == [EXTRACTION_ADMISSION_FLAG], (
        f"a budget-spent admission named the wrong refusal: {refused.flags!r}"
    )
    assert "admission used up the document budget" in caplog.text, (
        "the budget-spent refusal was silent: the branch's own log line never ran"
    )
    assert extraction_is_quiescent(), "the refused admission never refunded its slot"


def test_the_sync_door_refuses_a_non_positive_deadline():
    """Zero or negative never queues on the blocking door: it refuses before reserving."""
    refused = extract_off_loop_sync(_QUEUED, "application/pdf", deadline_seconds=0.0)
    assert refused.quality is Quality.FAILED, "a non-positive deadline parsed anyway"
    assert refused.flags == [EXTRACTION_DEADLINE_FLAG], (
        f"a non-positive deadline named the wrong refusal: {refused.flags!r}"
    )
    assert extraction_is_quiescent(), "a refused deadline left a slot spent"


def test_a_sync_admission_whose_budget_expired_refuses_and_refunds(monkeypatch, caplog):
    """The blocking door's own reservation can spend the budget: it refunds and refuses.

    The clock is scripted, so the reservation succeeds and the budget is already gone
    when the door reads it back -- no wall clock, no timing assertion.
    """
    monkeypatch.setattr(offload_mod, "time", types.SimpleNamespace(monotonic=lag_clock(0.0, 10.0)))
    refused = extract_off_loop_sync(_QUEUED, "application/pdf", deadline_seconds=1.0)
    assert refused.quality is Quality.FAILED, "a budget-spent admission parsed anyway"
    assert refused.flags == [EXTRACTION_ADMISSION_FLAG], (
        f"a budget-spent blocking admission named the wrong refusal: {refused.flags!r}"
    )
    assert "admission used up the document budget" in caplog.text, (
        "the blocking door's budget-spent refusal was silent"
    )
    assert extraction_is_quiescent(), "the blocking door's refused admission never refunded its slot"


async def test_a_submission_the_pool_refuses_refunds_its_slot(monkeypatch):
    """A pool that cannot take the work raises, and the admission slot is not stranded."""
    _refuse_every_submission(monkeypatch)
    with pytest.raises(RuntimeError, match="the pool refused the work"):
        await extract_off_loop(_QUEUED, "application/pdf", deadline_seconds=_WORKER_BUDGET)
    assert extraction_is_quiescent(), "a submission the pool refused stranded its admission slot"


def test_a_sync_submission_the_pool_refuses_refunds_its_slot(monkeypatch):
    """The blocking door refunds the slot it reserved when the pool refuses the work."""
    _refuse_every_submission(monkeypatch)
    with pytest.raises(RuntimeError, match="the pool refused the work"):
        extract_off_loop_sync(_QUEUED, "application/pdf", deadline_seconds=_WORKER_BUDGET)
    assert extraction_is_quiescent(), "a blocking submission the pool refused stranded its slot"
