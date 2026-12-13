"""One document budget: admission, fetch, and parse share a single clock.

A saturated gate refuses on the caller's remaining budget and names itself, a wait
occupies no thread, and a refused document's flag reaches the log.
"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import patch

from crawlutron.config.settings import CrawlerSettings
from crawlutron.runtime.resource_budget import document_extraction_concurrency
from crawlutron.transport import document as doc_mod
from crawlutron.transport import extraction_offload as offload_mod
from crawlutron.transport.extraction_offload import (
    EXTRACTION_ADMISSION_FLAG,
    EXTRACTION_DEADLINE_FLAG,
    extract_off_loop,
)
from crawlutron.transport.timeouts import Timeouts
from crawlutron.vocabulary.limits import (
    DEFAULT_EXTRACTION_DOC_ACQUIRE_FRACTION,
    DEFAULT_EXTRACTION_DOC_TIMEOUT,
)
from crawlutron_extract import Quality
from tests._clocks import await_until
from tests._extract_admission_harness import (
    BREACHED_DEADLINE,
    URL,
    await_extraction_quiescence,
    batch,
    finish,
    pdf_client,
    pdf_patch,
    refuse_app_dns,
    saturate,
)
from tests._extract_stubs import fast_parse, stalled_parse
from tests._policy_factories import canonical


async def test_parked_parse_threads_leave_the_default_pool_free():
    """Parses run on the document pool, so an unrelated to_thread caller still runs."""
    capacity = document_extraction_concurrency()
    release = threading.Event()
    with patch("crawlutron_extract.extract", stalled_parse(release)):
        parked = asyncio.gather(
            *[
                extract_off_loop(b"%PDF-1.4 body", "application/pdf", deadline_seconds=30.0)
                for _ in range(capacity)
            ]
        )
        await await_until(
            lambda: offload_mod.document_extraction_in_flight() == capacity,
            "the parked parses never reached their worker threads",
        )
        names = await asyncio.to_thread(lambda: threading.current_thread().name)
        release.set()
        await finish(parked, "the parked parses")
    assert not names.startswith("doc-parse"), "the unrelated caller ran on the document pool"


async def _refused_at_the_callers_budget(monkeypatch, deadline_seconds: float | None):
    """Saturate the gate, then submit one document under ``deadline_seconds``."""
    refuse_app_dns(monkeypatch)
    capacity = document_extraction_concurrency()
    entered: list[int] = []
    fetch_release = asyncio.Event()
    with saturate(entered, fetch_release, capacity), patch("crawlutron_extract.extract", fast_parse("held")):
        holders = batch(capacity)
        await await_until(lambda: len(entered) == capacity, "the admitted holders never fetched")
        refused = await finish(
            extract_off_loop(b"%PDF-1.4 bomb", "application/pdf", deadline_seconds=deadline_seconds),
            "the parked submission",
        )
        fetch_release.set()
        await finish(holders, "the admitted holders")
    return refused


async def test_a_parked_submission_gives_up_at_the_callers_own_budget(monkeypatch, caplog):
    """At defaults the wait is the caller's budget, not the ceiling's own 8 s clock."""
    refused = await _refused_at_the_callers_budget(monkeypatch, BREACHED_DEADLINE)

    assert refused.flags == [EXTRACTION_ADMISSION_FLAG], "a saturated gate must refuse by its own name"
    assert refused.quality is Quality.FAILED
    assert refused.metadata["refusal"] == EXTRACTION_ADMISSION_FLAG
    assert EXTRACTION_ADMISSION_FLAG in caplog.text, "the refusal was silent: no named log line"


async def test_the_acquire_ceiling_still_bounds_a_generous_deadline(monkeypatch, caplog):
    """A short ceiling binds even under a long caller budget, and names itself in the log."""
    monkeypatch.setattr(offload_mod, "document_admission_ceiling", lambda d, _f=0.02: d * _f)
    refused = await _refused_at_the_callers_budget(monkeypatch, 5.0)

    assert refused.flags == [EXTRACTION_ADMISSION_FLAG]
    assert "within 0.2 s" in caplog.text, "the ceiling never reached the refusal log"


def _stalled_breach(monkeypatch):
    """A parse the test holds past a 0.05 s deadline on an unsaturated gate."""
    release = threading.Event()
    monkeypatch.setattr("crawlutron_extract.extract", stalled_parse(release))
    return release


async def test_a_parse_breach_and_an_admission_refusal_are_distinguishable(monkeypatch):
    """The two refusals carry different flags and different metadata, never one word."""
    refused = await _refused_at_the_callers_budget(monkeypatch, BREACHED_DEADLINE)
    release = _stalled_breach(monkeypatch)
    try:
        breached = await extract_off_loop(
            b"%PDF-1.4 worn", "application/pdf", deadline_seconds=BREACHED_DEADLINE
        )
    finally:
        release.set()

    assert refused.flags == [EXTRACTION_ADMISSION_FLAG]
    assert breached.flags == [EXTRACTION_DEADLINE_FLAG]
    assert breached.metadata["refusal"] == EXTRACTION_DEADLINE_FLAG
    assert breached.metadata["refusal"] != refused.metadata["refusal"]
    await await_extraction_quiescence("the abandoned breach never refunded its admission slot")


async def test_a_parked_submission_never_blocks_ambient_thread_work(monkeypatch):
    """A caller waiting for a slot occupies no thread: ambient work finishes first."""
    refuse_app_dns(monkeypatch)
    monkeypatch.setattr(offload_mod, "document_admission_ceiling", lambda d, _f=0.4: d * _f)
    capacity = document_extraction_concurrency()
    order: list[str] = []
    entered: list[int] = []
    fetch_release = asyncio.Event()
    with saturate(entered, fetch_release, capacity), patch("crawlutron_extract.extract", fast_parse("held")):
        holders = batch(capacity)
        await await_until(lambda: len(entered) == capacity, "the admitted holders never fetched")
        parked = asyncio.gather(extract_off_loop(b"%PDF-1.4 bomb", "application/pdf", deadline_seconds=30.0))
        ambient = asyncio.gather(asyncio.to_thread(lambda: order.append("ambient")))
        await finish(ambient, "the ambient thread hop")
        assert order == ["ambient"], "the ambient thread hop never ran"
        assert not parked.done(), "the ambient hop freed the parked submission, proving nothing"
        fetch_release.set()
        await finish(holders, "the admitted holders")
        await finish(parked, "the parked submission")


async def test_a_document_refusal_flag_reaches_the_log(monkeypatch, caplog):
    """A breached document parse is named in the log, never discarded on the way out."""
    refuse_app_dns(monkeypatch)
    monkeypatch.setattr(doc_mod, "DEFAULT_EXTRACTION_DOC_TIMEOUT", BREACHED_DEADLINE)
    release = threading.Event()
    with pdf_patch(pdf_client()), patch("crawlutron_extract.extract", stalled_parse(release)):
        try:
            text = await finish(doc_mod.extract_document_text(canonical(URL)), "the breaching document")
        finally:
            release.set()
    assert text == "", "a breached document degraded to text"
    assert EXTRACTION_DEADLINE_FLAG in caplog.text, "the refusal flag was discarded before the caller"
    await await_extraction_quiescence("the abandoned document parse never refunded its admission slot")


async def test_the_held_deadline_reaches_the_fetch_not_only_the_parse(monkeypatch):
    """Held settings' deadline bounds the fetch too, not just the slot and the parse.

    Killer mutant: pass the raw ``timeout_seconds`` to the fetch -- it then resolves its
    read budget from the posture defaults and this spy records 11.5 for nothing.
    """
    refuse_app_dns(monkeypatch)
    held = CrawlerSettings.from_mapping({"CRAWLUTRON_EXTRACTION_DOC_TIMEOUT": "11.5"})
    resolved: list[float | None] = []
    real_for_request = Timeouts.for_request

    def _spy(timeout_seconds=None):
        resolved.append(timeout_seconds)
        return real_for_request(timeout_seconds)

    monkeypatch.setattr(Timeouts, "for_request", _spy)
    with pdf_patch(pdf_client()), patch("crawlutron_extract.extract", fast_parse("document")):
        text = await finish(
            doc_mod.extract_document_text(canonical(URL), settings=held), "the budgeted document"
        )
    assert text == "document", "the document did not reach the parse"
    assert resolved[:1] == [11.5], f"the fetch resolved its budget from {resolved}, not the held deadline"
    assert None not in resolved, "a hop fell back to the posture defaults inside the held deadline"


async def test_a_saturated_gate_refuses_under_the_default_ceiling():
    """The default ceiling binds inside the default document budget, so the parse survives."""
    ceiling = DEFAULT_EXTRACTION_DOC_TIMEOUT * DEFAULT_EXTRACTION_DOC_ACQUIRE_FRACTION
    assert ceiling < DEFAULT_EXTRACTION_DOC_TIMEOUT, "a ceiling at the deadline can never bind first"
