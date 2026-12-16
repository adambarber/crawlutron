"""The one extract() offload door bounds every parse: past the deadline it refuses.

The refusal is a flag on a failed result, so a wedged document is disclosed to the
caller instead of silently clamping output or pinning a shared executor thread.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from types import SimpleNamespace

import pytest

import crawlutron_extract
from crawlutron.transport import extraction_offload as offload_mod
from crawlutron.transport.extraction_offload import (
    EXTRACTION_DEADLINE_FLAG,
    extract_off_loop,
    extract_off_loop_sync,
    reserve_document_slot,
)
from crawlutron_extract import Extraction, ExtractLimits, Quality
from tests._clocks import HANG_GUARD_SECONDS, arrange_clock
from tests._extract_stubs import fast_parse, stalled_parse

#: A deadline short enough to be crossed by a parse the test is still holding open.
_BREACHED_DEADLINE = 0.05


@pytest.fixture
def release() -> Iterator[threading.Event]:
    gate = threading.Event()
    yield gate
    gate.set()


@pytest.fixture
def refusal_calls() -> list[bytes]:
    return []


def _raising_parse(error: BaseException) -> Callable[..., Extraction]:
    """A parse that raises the given error itself, never returning a result."""

    def parse(*args, **kwargs) -> Extraction:
        raise error

    return parse


def _recording_parse(monkeypatch) -> dict[str, object]:
    """Patch extract with a parse that records the kwargs of its one call."""
    seen: dict[str, object] = {}

    def parse(*args: object, **kwargs: object) -> Extraction:
        seen.update(kwargs)
        return Extraction(text="captured", quality=Quality.HIGH)

    monkeypatch.setattr(crawlutron_extract, "extract", parse)
    return seen


async def test_a_parse_past_the_deadline_is_a_flagged_refusal(monkeypatch, release):
    """Kills the mutant deleting the bound: the parse then returns and no flag appears."""
    monkeypatch.setattr(crawlutron_extract, "extract", stalled_parse(release))

    result = await extract_off_loop(b"%PDF-1.4 bomb", "application/pdf", deadline_seconds=_BREACHED_DEADLINE)

    assert result.flags == [EXTRACTION_DEADLINE_FLAG]
    assert result.quality is Quality.FAILED
    assert result.text == "" and result.markdown == ""


async def test_a_parse_inside_the_deadline_returns_the_extraction(monkeypatch):
    """The bound cannot swallow a fast parse: the returned payload survives whole."""
    monkeypatch.setattr(crawlutron_extract, "extract", fast_parse("kept text"))

    result = await extract_off_loop(b"%PDF-1.4 ok", "application/pdf", deadline_seconds=5.0)

    assert result.flags == []
    assert result.text == "kept text"


async def test_the_engine_deadline_reaches_the_door(monkeypatch, release):
    """The deadline is the engine's document budget, read at the door."""
    from crawlutron.transport import extraction_offload

    monkeypatch.setattr(extraction_offload, "DEFAULT_EXTRACTION_DOC_TIMEOUT", _BREACHED_DEADLINE)
    monkeypatch.setattr(crawlutron_extract, "extract", stalled_parse(release))

    result = await extract_off_loop(b"%PDF-1.4 knob", "application/pdf")

    assert result.flags == [EXTRACTION_DEADLINE_FLAG]


@pytest.mark.parametrize("deadline", [0, -1, -0.5])
async def test_a_non_positive_deadline_refuses_before_any_parse(monkeypatch, refusal_calls, deadline):
    """A disabled or negative deadline cannot mean "unbounded": it refuses outright."""
    monkeypatch.setattr(crawlutron_extract, "extract", lambda *a, **k: refusal_calls.append(b"ran"))

    result = await extract_off_loop(b"%PDF-1.4", "application/pdf", deadline_seconds=deadline)

    assert result.flags == [EXTRACTION_DEADLINE_FLAG]
    assert result.quality is Quality.FAILED
    assert refusal_calls == [], "a non-positive deadline still handed the body to a parse"


async def test_a_worker_timeout_error_is_the_workers_own(monkeypatch):
    """A parse that raises TimeoutError itself is not our breached deadline."""
    failure = TimeoutError("the parser's own bound")
    monkeypatch.setattr(crawlutron_extract, "extract", _raising_parse(failure))
    with pytest.raises(TimeoutError) as caught:
        await extract_off_loop(b"%PDF-1.4 tight", "application/pdf", deadline_seconds=30.0)

    assert str(caught.value) == "the parser's own bound", "the worker's TimeoutError must surface"


async def test_a_breach_is_a_refusal_never_mistaken_for_a_worker_timeout(monkeypatch, release):
    """The same exception type from our bound yields the flag, never a raise."""
    monkeypatch.setattr(crawlutron_extract, "extract", stalled_parse(release))

    result = await extract_off_loop(b"%PDF-1.4", "application/pdf", deadline_seconds=_BREACHED_DEADLINE)

    assert result.flags == [EXTRACTION_DEADLINE_FLAG]
    assert result.quality is Quality.FAILED


async def test_the_held_ceiling_reaches_the_async_admission_door(monkeypatch):
    """Kills the mutant dropping the kwarg: the offload would then use its own
    ceiling, so the pipeline's bound would be silently ignored."""
    from crawlutron.transport import content_pipeline

    seen: dict[str, object] = {}

    async def _spy(payload: bytes, content_type: str, **kwargs: object) -> Extraction:
        seen.update(kwargs)
        return Extraction(text="ok", quality=Quality.MEDIUM)

    monkeypatch.setattr(content_pipeline, "extract_off_loop", _spy)
    monkeypatch.setattr(content_pipeline, "document_admission_ceiling", lambda d, _f=0.5: d * _f)
    await content_pipeline.run_extraction(
        content=b"%PDF-1.4 x",
        decoded="",
        content_type="application/pdf",
        final_url=None,
        default_method="http_body",
        markdown=False,
    )
    assert seen["admission_ceiling_seconds"] == 5.0, "the async door kept the process ceiling"


def test_the_held_ceiling_reaches_the_sync_admission_door(monkeypatch):
    """Kills the same mutant on the sync door: one door is not the whole family."""
    from crawlutron.transport import content_pipeline

    seen: dict[str, object] = {}

    def _spy(payload: bytes, content_type: str, **kwargs: object) -> Extraction:
        seen.update(kwargs)
        return Extraction(text="ok", quality=Quality.MEDIUM)

    monkeypatch.setattr(content_pipeline, "extract_off_loop_sync", _spy)
    monkeypatch.setattr(content_pipeline, "document_admission_ceiling", lambda d, _f=0.5: d * _f)
    job = content_pipeline.ExtractionJob(
        content=b"%PDF-1.4 x",
        content_type="application/pdf",
        decoded="",
        final_url=None,
        default_method="http_body",
        markdown=False,
    )
    assert content_pipeline.extract_sync(job).text == "ok"
    assert seen["admission_ceiling_seconds"] == 5.0, "the sync door kept the process ceiling"


def test_the_sync_door_refuses_past_the_deadline(monkeypatch, release):
    """The sync door carries the same bound: past it, a flagged refusal, never a raise."""
    monkeypatch.setattr(crawlutron_extract, "extract", stalled_parse(release))

    result = extract_off_loop_sync(b"%PDF-1.4 bomb", "application/pdf", deadline_seconds=_BREACHED_DEADLINE)

    assert result.flags == [EXTRACTION_DEADLINE_FLAG]
    assert result.quality is Quality.FAILED


async def test_a_sync_parse_runs_through_the_worker_that_owns_its_slot(monkeypatch, release):
    """The sync door hands its body to the slot-owning worker, never an inline parse."""
    stalled = stalled_parse(release)
    reached = threading.Event()
    slot_owners: list[tuple[int, int]] = []

    def parse(*args: object, **kwargs: object) -> Extraction:
        slot_owners.append((threading.get_ident(), offload_mod.document_extraction_in_flight()))
        reached.set()
        return stalled(*args, **kwargs)

    monkeypatch.setattr(crawlutron_extract, "extract", parse)
    parsed: list[Extraction] = []
    caller = threading.Thread(
        target=lambda: parsed.append(
            extract_off_loop_sync(b"%PDF-1.4 ok", "application/pdf", deadline_seconds=HANG_GUARD_SECONDS)
        )
    )
    caller.start()
    try:
        assert reached.wait(HANG_GUARD_SECONDS), "the sync parse never reached the worker that owns its slot"
    finally:
        release.set()
        caller.join()
    assert len(parsed) == 1 and offload_mod.document_extraction_in_flight() == 0
    assert len(slot_owners) == 1, "the sync door ran its body more than once"
    worker_thread, in_flight = slot_owners[0]
    assert in_flight == 1, "the parse ran outside the slot its worker owns"
    assert worker_thread != caller.ident, "the sync parse ran inline on the caller's thread"


def test_the_slot_is_owned_before_the_parse_body_runs(monkeypatch):
    """Kills the order mutant moving begin_parse after the parse: entry would read 0."""
    seen: list[int] = []

    def parse(*args: object, **kwargs: object) -> Extraction:
        seen.append(offload_mod.document_extraction_in_flight())
        return Extraction(text="inside", quality=Quality.MEDIUM)

    monkeypatch.setattr(crawlutron_extract, "extract", parse)

    result = extract_off_loop_sync(b"%PDF-1.4 ok", "application/pdf", deadline_seconds=HANG_GUARD_SECONDS)

    assert seen == [1], "the parse body ran before its worker recorded the slot it owns"
    assert result.flags == []


async def test_the_parse_receives_the_slots_deadline(monkeypatch):
    """Kills the mutant dropping the replace: the parse would then see deadline None."""
    seen = _recording_parse(monkeypatch)
    slot = await reserve_document_slot(deadline_seconds=HANG_GUARD_SECONDS)
    assert slot is not None, "a free gate slot is expected in this test"
    try:
        await extract_off_loop(b"%PDF-1.4 x", "application/pdf", slot=slot)
    finally:
        slot.release()
    limits = seen["limits"]
    assert isinstance(limits, ExtractLimits)
    assert limits.deadline == slot.deadline, "the parse ran on a different deadline than its slot"


def test_the_sync_door_hands_the_reserved_slots_deadline_to_the_parse(monkeypatch):
    """Kills the same mutant on the sync door: one door is not the whole family."""
    state, clock = arrange_clock()
    monkeypatch.setattr(offload_mod, "time", SimpleNamespace(monotonic=clock))
    seen = _recording_parse(monkeypatch)
    extract_off_loop_sync(b"%PDF-1.4 x", "application/pdf", deadline_seconds=HANG_GUARD_SECONDS)
    limits = seen["limits"]
    assert isinstance(limits, ExtractLimits)
    assert limits.deadline == state["now"] + HANG_GUARD_SECONDS, (
        "the sync door did not stamp the slot's deadline on the parse"
    )
