"""Admission ceilings: a saturated document gate refuses at a bounded wait, never forever.

The slot-accounting tests live beside these; this file owns only the wait bound and
the two explicit ceilings a caller may hold: the configured one and its own.
"""

from __future__ import annotations

import asyncio

import pytest

from crawlutron.runtime.resource_budget import document_extraction_concurrency
from crawlutron.transport import document as doc_mod
from crawlutron.transport import extraction_offload as offload_mod
from crawlutron.transport.content_pipeline import ExtractionJob, extract_sync
from crawlutron.transport.extraction_offload import (
    EXTRACTION_ADMISSION_FLAG,
    extract_off_loop,
    extract_off_loop_sync,
)
from crawlutron_extract import Quality
from tests._clocks import await_until
from tests._extract_admission_harness import (
    URL,
    batch,
    extraction_is_quiescent,
    finish,
    refuse_app_dns,
    saturate,
)
from tests._policy_factories import canonical

#: An acquire ceiling a parked wait crosses: these tests hold every slot in the gate.
_SHORT_CEILING_FRACTION = 0.05 / 10.0


@pytest.fixture(autouse=True)
def assert_no_leaked_extraction_in_flight_at_entry():
    """No earlier test may pass a spent admission slot into this one."""
    assert extraction_is_quiescent(), "a previous test left an admission slot spent into this one"
    yield


async def test_a_parked_submission_gives_up_at_the_configured_acquire_ceiling(monkeypatch, caplog):
    """A saturated gate refuses while every slot is still held, instead of parking forever."""
    refuse_app_dns(monkeypatch)
    monkeypatch.setattr(doc_mod, "document_admission_ceiling", lambda d, _f=_SHORT_CEILING_FRACTION: d * _f)
    capacity = document_extraction_concurrency()
    entered: list[int] = []
    release = asyncio.Event()
    with saturate(entered, release, capacity):
        admitted = batch(capacity)
        await await_until(lambda: len(entered) == capacity, "the admitted extractions never fetched")
        refused = await finish(doc_mod.extract_document_text(canonical(URL)), "the parked submission")
        release.set()
        assert list(await finish(admitted, "the admitted extractions")) == [""] * capacity
    assert refused == "", "a refused admission must not report document text"
    assert EXTRACTION_ADMISSION_FLAG in caplog.text, "the refusal was silent: no named log line"


async def test_the_sync_door_refuses_at_the_ceiling_instead_of_blocking(monkeypatch):
    """The blocking door gives up at the same ceiling instead of pinning its thread."""
    refuse_app_dns(monkeypatch)
    monkeypatch.setattr(
        offload_mod, "document_admission_ceiling", lambda d, _f=_SHORT_CEILING_FRACTION: d * _f
    )
    capacity = document_extraction_concurrency()
    entered: list[int] = []
    release = asyncio.Event()
    with saturate(entered, release, capacity):
        admitted = batch(capacity)
        await await_until(lambda: len(entered) == capacity, "the admitted extractions never fetched")
        refused = await finish(
            asyncio.to_thread(extract_off_loop_sync, b"%PDF-1.7 body", "application/pdf"),
            "the blocking sync door",
        )
        release.set()
        await finish(admitted, "the admitted extractions")
    assert refused.quality is Quality.FAILED, "a refused admission read as a parsed document"
    assert refused.flags == [EXTRACTION_ADMISSION_FLAG], "the refusal carried no name"


async def test_html_extraction_never_queues_behind_a_saturated_document_gate(monkeypatch):
    """The HTML hot path parses on its own pool, so a PDF-saturated gate cannot defer it."""
    refuse_app_dns(monkeypatch)
    capacity = document_extraction_concurrency()
    entered: list[int] = []
    release = asyncio.Event()
    job = ExtractionJob(
        content=b"<html><body><p>hot path</p></body></html>",
        content_type="text/html",
        decoded="hot path",
        final_url=canonical("http://example.com/page"),
        default_method="http_html",
        markdown=False,
    )
    with saturate(entered, release, capacity):
        admitted = batch(capacity)
        await await_until(lambda: len(entered) == capacity, "the admitted extractions never fetched")
        extracted = await finish(asyncio.to_thread(extract_sync, job), "the HTML hot path")
        release.set()
        await finish(admitted, "the admitted documents")
    assert extracted.text, "the HTML body yielded no text through the hot path"


async def test_an_explicit_ceiling_overrides_the_configured_one(monkeypatch, caplog):
    """The held ceiling governs: the refusal names it, never the process default.

    A mutant dropping the kwarg logs the configured 8 s wait instead of 0.05 s.
    """
    refuse_app_dns(monkeypatch)
    capacity = document_extraction_concurrency()
    entered: list[int] = []
    release = asyncio.Event()
    with saturate(entered, release, capacity):
        admitted = batch(capacity)
        await await_until(lambda: len(entered) == capacity, "the admitted extractions never fetched")
        refused = await extract_off_loop(
            b"%PDF-1.4 held", "application/pdf", deadline_seconds=5.0, admission_ceiling_seconds=0.05
        )
        release.set()
        await finish(admitted, "the admitted extractions")
    assert refused.flags == [EXTRACTION_ADMISSION_FLAG], "a saturated gate admitted the held document"
    assert "within 0.05 s" in caplog.text, "the refusal named the configured ceiling, not the held one"


@pytest.mark.parametrize("fraction", [0.0, -0.1])
async def test_a_non_positive_ceiling_refuses_without_queueing(monkeypatch, fraction):
    """Zero and negative never queue; a positive ceiling is the only one that waits."""
    refuse_app_dns(monkeypatch)
    monkeypatch.setattr(doc_mod, "document_admission_ceiling", lambda d, _f=fraction: d * _f)
    capacity = document_extraction_concurrency()
    entered: list[int] = []
    release = asyncio.Event()
    with saturate(entered, release, capacity):
        admitted = batch(capacity)
        await await_until(lambda: len(entered) == capacity, "the admitted extractions never fetched")
        refused = await finish(doc_mod.extract_document_text(canonical(URL)), "the bounded submission")
        release.set()
        await finish(admitted, "the admitted extractions")
    assert refused == "", f"a {fraction} fraction-of-deadline ceiling still admitted a document"
