"""The one extract() offload door bounds every parse: past the deadline it refuses.

The refusal is a flag on a failed result, so a wedged document is disclosed to the
caller instead of silently clamping output or pinning a shared executor thread.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator

import pytest

import crawlutron_extract
from crawlutron.transport.extraction_offload import EXTRACTION_DEADLINE_FLAG, extract_off_loop
from crawlutron_extract import Extraction, Quality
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


async def test_the_operator_knob_reaches_the_door(monkeypatch, release):
    """The deadline is the declared operator knob, not a module constant."""
    monkeypatch.setenv("CRAWLUTRON_EXTRACTION_DOC_TIMEOUT", str(_BREACHED_DEADLINE))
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
