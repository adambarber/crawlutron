"""A queued document extraction pins no body, and an oversized one never parses.

Admission is taken before the fetch and handed back on every exit, so a saturated
pool parks the next submission with no bytes read; the length cap refuses first.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
from collections.abc import Awaitable
from unittest.mock import patch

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
from crawlutron_extract import Extraction, Quality
from tests._clocks import HANG_GUARD_SECONDS, await_until
from tests._extract_stubs import fast_parse, stalled_parse
from tests._fetcher_factories import (
    MockResponse,
    dispatching_transport_client,
    scripted_transport_client,
)
from tests._policy_factories import canonical

_URL = "http://example.com/sample.pdf"
#: A deadline short enough to be crossed by a parse the test is still holding open.
_BREACHED_DEADLINE = 0.05
#: Bounded scheduling turns: enough for a submission to reach its first real await.
_SPIN = 100


def _refuse_app_dns(monkeypatch) -> None:
    """The egress proxy owns DNS; a document fetch that resolved would be a defect."""
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "0")

    def refuse(*_args, **_kwargs):
        raise AssertionError("the document fetch must not resolve its target")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def _gated_client(entered: list[int], release: asyncio.Event):
    """A transport whose answer parks until the test releases it."""

    async def handler(_request):
        entered.append(len(entered))
        await release.wait()
        return MockResponse(200, {"content-type": "application/pdf"}, b"")

    return dispatching_transport_client(handler)


def _package_extractor_spy(calls: list[bytes]):
    """A package-extractor stand-in that records a breach instead of parsing."""

    def spy(body: bytes, content_type: str, *, url: str | None = None, limits: object = None) -> object:
        calls.append(body)
        raise AssertionError("the package extractor must not see an oversized document")

    return spy


async def _spend_turns(until) -> None:
    """Give the event loop bounded turns for a submission to become observable."""
    for _ in range(_SPIN):
        if until():
            return
        await asyncio.sleep(0)


async def _finish[T](submission: Awaitable[T], what: str) -> T:
    """Await one submission under the hang guard: a retired slot reds by name, never hangs."""
    try:
        return await asyncio.wait_for(submission, HANG_GUARD_SECONDS)
    except TimeoutError as exc:
        raise AssertionError(f"{what} never finished within the hang guard") from exc


async def test_a_saturated_pool_parks_the_next_submission_before_any_fetch(monkeypatch):
    """Every slot held: the next submission fetches nothing, so no body is pinned."""
    _refuse_app_dns(monkeypatch)
    capacity = document_extraction_concurrency()
    release = asyncio.Event()
    entered: list[int] = []
    with patch(
        "crawlutron.transport.http_client_pool.get_async_http_client",
        return_value=_gated_client(entered, release),
    ):
        # gather schedules every submission at once and stays an awaitable, so the
        # 9th submission can be inspected while the 8 admitted ones are parked.
        admitted = asyncio.gather(*[doc_mod.extract_document_text(canonical(_URL)) for _ in range(capacity)])
        await _spend_turns(lambda: len(entered) == capacity)
        assert len(entered) == capacity, "the admitted extractions never fetched"
        parked = asyncio.gather(doc_mod.extract_document_text(canonical(_URL)))
        await _spend_turns(parked.done)
        assert len(entered) == capacity, (
            "the queued submission fetched while every admission slot was held: "
            "its body bytes are pinned outside admission"
        )
        assert not parked.done(), "the queued submission finished while every slot was held"
        release.set()
        results = list(await _finish(admitted, "the admitted extractions")) + list(
            await _finish(parked, "the queued submission")
        )
    assert entered == list(range(capacity + 1)), "the queued submission fetched before a held one released"
    assert results == [""] * (capacity + 1)


async def test_an_oversized_document_is_refused_before_the_package_extractor(monkeypatch):
    """A declared length over the cap refuses at the fetch edge, before any parse."""
    _refuse_app_dns(monkeypatch)
    calls: list[bytes] = []
    oversized = MockResponse(
        200,
        {"content-type": "application/pdf", "content-length": str(1 << 40)},
    )
    with (
        patch(
            "crawlutron.transport.http_client_pool.get_async_http_client",
            return_value=scripted_transport_client([oversized]),
        ),
        patch("crawlutron_extract.extract", _package_extractor_spy(calls)),
    ):
        text = await _finish(doc_mod.extract_document_text(canonical(_URL)), "the oversized document")
    assert text == "", "an oversized document degrades to empty text"
    assert calls == [], "the package extractor ran on a body that breached the byte cap"


def _pdf_client():
    """A transport answering every hop with one short PDF body."""

    async def handler(_request):
        return MockResponse(200, {"content-type": "application/pdf"}, b"%PDF-1.4 body")

    return dispatching_transport_client(handler)


async def test_every_failed_extraction_returns_its_admission_slot(monkeypatch):
    """Slots come back from FAILED extractions: capacity spent on failures frees again."""
    _refuse_app_dns(monkeypatch)
    capacity = document_extraction_concurrency()
    parse_calls: list[bytes] = []

    def extractor(
        body: bytes, content_type: str, *, url: str | None = None, limits: object = None
    ) -> Extraction:
        parse_calls.append(body)
        if len(parse_calls) <= capacity:
            raise RuntimeError("the parser failed this document")
        return Extraction(markdown="recovered")

    with (
        patch("crawlutron.transport.http_client_pool.get_async_http_client", return_value=_pdf_client()),
        patch("crawlutron_extract.extract", extractor),
    ):
        failed = await _finish(
            asyncio.gather(*[doc_mod.extract_document_text(canonical(_URL)) for _ in range(capacity)]),
            "the failed extractions",
        )
        assert list(failed) == [""] * capacity, "a failed extraction must degrade to empty text"
        assert len(parse_calls) == capacity, "every failed extraction must have reached the parser"
        following = asyncio.gather(doc_mod.extract_document_text(canonical(_URL)))
        assert list(await _finish(following, "the extraction after failed ones")) == ["recovered"], (
            "the extraction after failed ones must succeed"
        )
        assert len(parse_calls) == capacity + 1, (
            "the extraction after exhausted slots never reached the parser"
        )


def _batch(count: int):
    """One submission burst, scheduled before the gate ever runs."""
    return asyncio.gather(*[doc_mod.extract_document_text(canonical(_URL)) for _ in range(count)])


async def test_cancelled_admissions_never_retire_a_slot(monkeypatch):
    """A cancellation, while parked or after the grant, returns exactly its own slot."""
    _refuse_app_dns(monkeypatch)
    capacity = document_extraction_concurrency()
    entered: list[int] = []
    release = asyncio.Event()
    with patch(
        "crawlutron.transport.http_client_pool.get_async_http_client",
        return_value=_gated_client(entered, release),
    ):
        holders = _batch(capacity)
        await await_until(lambda: len(entered) == capacity, "the admitted holders never fetched")
        parked = _batch(1)
        await _spend_turns(parked.done)
        assert not parked.done(), "the queued submission finished while every slot was held"
        parked.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await parked
        release.set()
        assert list(await _finish(holders, "the admitted holders")) == [""] * capacity
        release.clear()
        # The withdrawn wait retired no slot: the next full batch all gets in.
        granted = _batch(capacity)
        await await_until(
            lambda: len(entered) == 2 * capacity,
            "a cancellation while parked retired an admission slot",
        )
        granted.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await granted
        third = _batch(capacity)
        await await_until(
            lambda: len(entered) == 3 * capacity,
            "a cancellation after the grant retired an admission slot",
        )
        over = _batch(1)
        await _spend_turns(over.done)
        assert not over.done(), "a cancelled slot came back twice: the gate over-admits"
        release.set()
        assert list(await _finish(third, "the third batch")) == [""] * capacity
        await _finish(over, "the over-admitted submission")


def _pdf_patch(client):
    """Serve every document hop from one stand-in transport."""
    return patch("crawlutron.transport.http_client_pool.get_async_http_client", return_value=client)


async def _time_out_capacity(capacity: int) -> list[str]:
    """Send ``capacity`` documents through the stalled parse; return their texts."""
    submitted = asyncio.gather(*[doc_mod.extract_document_text(canonical(_URL)) for _ in range(capacity)])
    return list(await _finish(submitted, "the timed-out documents"))


async def _assert_the_slots_stay_spent(capacity: int) -> None:
    """The in-flight count names the stranded parses; a refunded slot would fetch."""
    await await_until(
        lambda: offload_mod.document_extraction_in_flight() == capacity,
        "the timed-out parses are not still running on their worker threads",
    )
    entered: list[int] = []
    fetch_release = asyncio.Event()
    with _pdf_patch(_gated_client(entered, fetch_release)):
        parked = asyncio.gather(doc_mod.extract_document_text(canonical(_URL)))
        await _spend_turns(parked.done)
        assert entered == [], (
            "a timed-out parse refunded its admission slot while its worker thread was still parsing"
        )
        fetch_release.set()


async def test_a_timed_out_document_keeps_its_slot_until_its_thread_ends(monkeypatch):
    """The deadline frees the waiter: capacity stays spent until each thread ends."""
    _refuse_app_dns(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_EXTRACTION_DOC_TIMEOUT", str(_BREACHED_DEADLINE))
    capacity = document_extraction_concurrency()
    release = threading.Event()
    with _pdf_patch(_pdf_client()), patch("crawlutron_extract.extract", stalled_parse(release)):
        try:
            assert await _time_out_capacity(capacity) == [""] * capacity, "a breach must refuse"
            await _assert_the_slots_stay_spent(capacity)
        finally:
            release.set()
        await await_until(
            lambda: offload_mod.document_extraction_in_flight() == 0,
            "the abandoned parses never released their in-flight count",
        )
        with _pdf_patch(_pdf_client()), patch("crawlutron_extract.extract", fast_parse("recovered")):
            assert await _time_out_capacity(capacity) == ["recovered"] * capacity, (
                "the slot did not come back when the abandoned thread ended"
            )


async def test_a_parse_runs_on_the_extraction_pool_not_the_loop_default_executor(monkeypatch):
    """Extraction has its own executor, so abandoned parses cannot starve the loop's."""
    parse_threads: list[str] = []
    default_threads: list[str] = []

    def parse(*_args, **_kwargs) -> Extraction:
        parse_threads.append(threading.current_thread().name)
        return Extraction(text="ok")

    def default_work() -> None:
        default_threads.append(threading.current_thread().name)

    with patch("crawlutron_extract.extract", parse):
        result = await extract_off_loop(b"%PDF-1.4 ok", "application/pdf", deadline_seconds=5.0)
        await asyncio.to_thread(default_work)

    assert result.text == "ok"
    assert parse_threads[0].startswith("doc-parse"), "the parse ran on a shared executor"
    assert not default_threads[0].startswith("doc-parse"), "the default executor was replaced by the pool"


async def test_a_healthy_parse_leaves_no_in_flight_parse(monkeypatch):
    """A healthy parse releases its slot and its accounting on the normal path."""
    with patch("crawlutron_extract.extract", fast_parse("kept text")):
        result = await extract_off_loop(b"%PDF-1.4 ok", "application/pdf", deadline_seconds=5.0)
    assert result.text == "kept text"
    assert offload_mod.document_extraction_in_flight() == 0


#: A ceiling short enough that a parked wait crosses it while the test holds the gate.
_SHORT_CEILING = "0.05"


def _saturate(entered: list[int], release: asyncio.Event, capacity: int):
    """Admit ``capacity`` documents and hold every slot at the stalled fetch."""
    return patch(
        "crawlutron.transport.http_client_pool.get_async_http_client",
        return_value=_gated_client(entered, release),
    )


async def test_a_parked_submission_gives_up_at_the_configured_acquire_ceiling(monkeypatch, caplog):
    """A saturated gate refuses while every slot is still held, instead of parking forever."""
    _refuse_app_dns(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_EXTRACTION_DOC_ACQUIRE_TIMEOUT", _SHORT_CEILING)
    capacity = document_extraction_concurrency()
    entered: list[int] = []
    release = asyncio.Event()
    with _saturate(entered, release, capacity):
        admitted = _batch(capacity)
        await _spend_turns(lambda: len(entered) == capacity)
        refused = await _finish(doc_mod.extract_document_text(canonical(_URL)), "the parked submission")
        release.set()
        assert list(await _finish(admitted, "the admitted extractions")) == [""] * capacity
    assert refused == "", "a refused admission must not report document text"
    assert EXTRACTION_ADMISSION_FLAG in caplog.text, "the refusal was silent: no named log line"


async def test_the_sync_door_refuses_at_the_ceiling_instead_of_blocking(monkeypatch):
    """The blocking door gives up at the same ceiling instead of pinning its thread."""
    _refuse_app_dns(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_EXTRACTION_DOC_ACQUIRE_TIMEOUT", _SHORT_CEILING)
    capacity = document_extraction_concurrency()
    entered: list[int] = []
    release = asyncio.Event()
    with _saturate(entered, release, capacity):
        admitted = _batch(capacity)
        await _spend_turns(lambda: len(entered) == capacity)
        refused = await _finish(
            asyncio.to_thread(extract_off_loop_sync, b"%PDF-1.7 body", "application/pdf"),
            "the blocking sync door",
        )
        release.set()
        await _finish(admitted, "the admitted extractions")
    assert refused.quality is Quality.FAILED, "a refused admission read as a parsed document"
    assert refused.flags == [EXTRACTION_ADMISSION_FLAG], "the refusal carried no name"


async def test_html_extraction_never_queues_behind_a_saturated_document_gate(monkeypatch):
    """The HTML hot path parses on its own pool, so a PDF-saturated gate cannot defer it."""
    _refuse_app_dns(monkeypatch)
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
    with _saturate(entered, release, capacity):
        admitted = _batch(capacity)
        await _spend_turns(lambda: len(entered) == capacity)
        extracted = await _finish(asyncio.to_thread(extract_sync, job), "the HTML hot path")
        release.set()
        await _finish(admitted, "the admitted documents")
    assert extracted.text, "the HTML body yielded no text through the hot path"


@pytest.mark.parametrize("ceiling", ["0", "-1"])
async def test_a_non_positive_ceiling_refuses_without_queueing(monkeypatch, ceiling):
    """Zero and negative never queue; a positive ceiling is the only one that waits."""
    _refuse_app_dns(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_EXTRACTION_DOC_ACQUIRE_TIMEOUT", ceiling)
    capacity = document_extraction_concurrency()
    entered: list[int] = []
    release = asyncio.Event()
    with _saturate(entered, release, capacity):
        admitted = _batch(capacity)
        await _spend_turns(lambda: len(entered) == capacity)
        refused = await _finish(doc_mod.extract_document_text(canonical(_URL)), "the bounded submission")
        release.set()
        await _finish(admitted, "the admitted extractions")
    assert refused == "", f"a {ceiling}s ceiling still admitted a document"


async def test_parked_parse_threads_leave_the_default_pool_free(monkeypatch):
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
        await _finish(parked, "the parked parses")
    assert not names.startswith("doc-parse"), "the unrelated caller ran on the document pool"
