"""The one extract() offload door bounds every parse: past the deadline it refuses.

The refusal is a flag on a failed result, so a wedged document is disclosed to the
caller instead of silently clamping output or pinning a shared executor thread.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest

import crawlutron_extract
from crawlutron.transport.extraction_offload import EXTRACTION_DEADLINE_FLAG, extract_off_loop
from crawlutron_extract import Extraction, Quality

#: A slow parse's ceiling: the stub is released by the test, never by a timer.
_STUB_CEILING_SECONDS = 5.0
#: A deadline short enough to be crossed by a parse the test is still holding open.
_BREACHED_DEADLINE = 0.05


@pytest.fixture
def release() -> Iterator[threading.Event]:
    gate = threading.Event()
    yield gate
    gate.set()


def _stalled_parse(gate: threading.Event):
    """A parse that blocks until the test releases it, never returning first."""

    def parse(*args, **kwargs) -> Extraction:
        gate.wait(_STUB_CEILING_SECONDS)
        return Extraction(text="late text", quality=Quality.MEDIUM)

    return parse


def _fast_parse(text: str):
    def parse(*args, **kwargs) -> Extraction:
        return Extraction(text=text, quality=Quality.MEDIUM)

    return parse


async def test_a_parse_past_the_deadline_is_a_flagged_refusal(monkeypatch, release):
    """Kills the mutant deleting the bound: the parse then returns and no flag appears."""
    monkeypatch.setattr(crawlutron_extract, "extract", _stalled_parse(release))

    result = await extract_off_loop(b"%PDF-1.4 bomb", "application/pdf", deadline_seconds=_BREACHED_DEADLINE)

    assert result.flags == [EXTRACTION_DEADLINE_FLAG]
    assert result.quality is Quality.FAILED
    assert result.text == "" and result.markdown == ""


async def test_a_parse_inside_the_deadline_returns_the_extraction(monkeypatch):
    """The bound cannot swallow a fast parse: the returned payload survives whole."""
    monkeypatch.setattr(crawlutron_extract, "extract", _fast_parse("kept text"))

    result = await extract_off_loop(b"%PDF-1.4 ok", "application/pdf", deadline_seconds=5.0)

    assert result.flags == []
    assert result.text == "kept text"


async def test_the_operator_knob_reaches_the_door(monkeypatch, release):
    """The deadline is the declared operator knob, not a module constant."""
    monkeypatch.setenv("CRAWLUTRON_EXTRACTION_DOC_TIMEOUT", str(_BREACHED_DEADLINE))
    monkeypatch.setattr(crawlutron_extract, "extract", _stalled_parse(release))

    result = await extract_off_loop(b"%PDF-1.4 knob", "application/pdf")

    assert result.flags == [EXTRACTION_DEADLINE_FLAG]
