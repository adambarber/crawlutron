"""Document admission: a queued extraction pins no body, and a refund belongs to the thread.

Admission is taken before the fetch; a timed-out parse keeps its slot until its worker
thread ends, so a zero in-flight count never proves the gate came back.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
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
from crawlutron_admit.task_scope import Grace, NamedRegistry, ScopeRefused, TaskScope
from crawlutron_admit.values import Count, Duration
from crawlutron_extract import Extraction, Quality
from tests._async_harnesses import collected_loop_failures
from tests._clocks import await_until
from tests._extract_admission_harness import (
    BREACHED_DEADLINE,
    NO_BUDGET_SECONDS,
    URL,
    await_extraction_quiescence,
    batch,
    extraction_is_quiescent,
    finish,
    gated_client,
    pdf_client,
    pdf_patch,
    probe_vacancy_after_a_withheld_refund,
    refuse_app_dns,
    saturate,
    stubborn_quiescence_wait,
)
from tests._extract_stubs import fast_parse, stalled_parse
from tests._fetcher_factories import MockResponse, scripted_transport_client
from tests._policy_factories import canonical

_SPIN = 100

#: An acquire ceiling a parked wait crosses: the ceiling tests hold every slot in the gate.
_SHORT_CEILING_SECONDS = 0.05
_SHORT_CEILING_FRACTION = _SHORT_CEILING_SECONDS / 10.0


def _assert_extraction_gate_is_clean() -> None:
    """A leaked parse from an earlier test fails here by name, never silently."""
    assert extraction_is_quiescent(), "a previous test left an admission slot spent into this one"


@pytest.fixture(autouse=True)
def assert_no_leaked_extraction_in_flight_at_entry():
    """No earlier test may pass a spent admission slot into this one."""
    _assert_extraction_gate_is_clean()
    yield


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


async def test_a_saturated_pool_parks_the_next_submission_before_any_fetch(monkeypatch):
    """Every slot held: the next submission fetches nothing, so no body is pinned."""
    refuse_app_dns(monkeypatch)
    capacity = document_extraction_concurrency()
    release = asyncio.Event()
    entered: list[int] = []
    with patch(
        "crawlutron.transport.http_client_pool.get_async_http_client",
        return_value=gated_client(entered, release),
    ):
        # gather schedules every submission at once and stays an awaitable, so the
        # 9th submission can be inspected while the 8 admitted ones are parked.
        admitted = asyncio.gather(*[doc_mod.extract_document_text(canonical(URL)) for _ in range(capacity)])
        await await_until(lambda: len(entered) == capacity, "the admitted extractions never fetched")
        assert len(entered) == capacity, "the admitted extractions never fetched"
        parked = asyncio.gather(doc_mod.extract_document_text(canonical(URL)))
        await _spend_turns(parked.done)
        assert len(entered) == capacity, (
            "the queued submission fetched while every admission slot was held: "
            "its body bytes are pinned outside admission"
        )
        assert not parked.done(), "the queued submission finished while every slot was held"
        release.set()
        results = list(await finish(admitted, "the admitted extractions")) + list(
            await finish(parked, "the queued submission")
        )
    assert entered == list(range(capacity + 1)), "the queued submission fetched before a held one released"
    assert results == [""] * (capacity + 1)


async def test_an_oversized_document_is_refused_before_the_package_extractor(monkeypatch):
    """A declared length over the cap refuses at the fetch edge, before any parse."""
    refuse_app_dns(monkeypatch)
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
        text = await finish(doc_mod.extract_document_text(canonical(URL)), "the oversized document")
    assert text == "", "an oversized document degrades to empty text"
    assert calls == [], "the package extractor ran on a body that breached the byte cap"


async def test_every_failed_extraction_returns_its_admission_slot(monkeypatch):
    """Slots come back from FAILED extractions: capacity spent on failures frees again."""
    refuse_app_dns(monkeypatch)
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
        patch("crawlutron.transport.http_client_pool.get_async_http_client", return_value=pdf_client()),
        patch("crawlutron_extract.extract", extractor),
    ):
        failed = await finish(
            asyncio.gather(*[doc_mod.extract_document_text(canonical(URL)) for _ in range(capacity)]),
            "the failed extractions",
        )
        assert list(failed) == [""] * capacity, "a failed extraction must degrade to empty text"
        assert len(parse_calls) == capacity, "every failed extraction must have reached the parser"
        following = asyncio.gather(doc_mod.extract_document_text(canonical(URL)))
        assert list(await finish(following, "the extraction after failed ones")) == ["recovered"], (
            "the extraction after failed ones must succeed"
        )
        assert len(parse_calls) == capacity + 1, (
            "the extraction after exhausted slots never reached the parser"
        )


async def test_cancelled_admissions_never_retire_a_slot(monkeypatch):
    """A cancellation, while parked or after the grant, returns exactly its own slot."""
    refuse_app_dns(monkeypatch)
    capacity = document_extraction_concurrency()
    entered: list[int] = []
    release = asyncio.Event()
    with patch(
        "crawlutron.transport.http_client_pool.get_async_http_client",
        return_value=gated_client(entered, release),
    ):
        holders = batch(capacity)
        await await_until(lambda: len(entered) == capacity, "the admitted holders never fetched")
        parked = batch(1)
        await _spend_turns(parked.done)
        assert not parked.done(), "the queued submission finished while every slot was held"
        parked.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await parked
        release.set()
        assert list(await finish(holders, "the admitted holders")) == [""] * capacity
        release.clear()
        # The withdrawn wait retired no slot: the next full batch all gets in.
        granted = batch(capacity)
        await await_until(
            lambda: len(entered) == 2 * capacity,
            "a cancellation while parked retired an admission slot",
        )
        granted.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await granted
        third = batch(capacity)
        await await_until(
            lambda: len(entered) == 3 * capacity,
            "a cancellation after the grant retired an admission slot",
        )
        over = batch(1)
        await _spend_turns(over.done)
        assert not over.done(), "a cancelled slot came back twice: the gate over-admits"
        release.set()
        assert list(await finish(third, "the third batch")) == [""] * capacity
        await finish(over, "the over-admitted submission")


async def _time_out_capacity(capacity: int) -> list[str]:
    """Send ``capacity`` documents through the stalled parse; return their texts."""
    submitted = asyncio.gather(*[doc_mod.extract_document_text(canonical(URL)) for _ in range(capacity)])
    return list(await finish(submitted, "the timed-out documents"))


async def _assert_the_slots_stay_spent(capacity: int) -> None:
    """The in-flight count names the stranded parses; a refunded slot would fetch."""
    await await_until(
        lambda: offload_mod.document_extraction_in_flight() == capacity,
        "the timed-out parses are not still running on their worker threads",
    )
    entered: list[int] = []
    fetch_release = asyncio.Event()
    with pdf_patch(gated_client(entered, fetch_release)):
        parked = asyncio.gather(doc_mod.extract_document_text(canonical(URL)))
        fetch_release.set()
        assert list(await finish(parked, "the parked submission")) == [""]
        assert entered == [], (
            "a timed-out parse refunded its admission slot while its worker thread was still parsing"
        )


async def test_a_timed_out_document_keeps_its_slot_until_its_thread_ends(monkeypatch):
    """The deadline frees the waiter: capacity stays spent until each thread ends."""
    refuse_app_dns(monkeypatch)
    monkeypatch.setattr(doc_mod, "DEFAULT_EXTRACTION_DOC_TIMEOUT", BREACHED_DEADLINE)
    monkeypatch.setattr(offload_mod, "DEFAULT_EXTRACTION_DOC_TIMEOUT", BREACHED_DEADLINE)
    capacity = document_extraction_concurrency()
    release = threading.Event()
    with pdf_patch(pdf_client()), patch("crawlutron_extract.extract", stalled_parse(release)):
        try:
            assert await _time_out_capacity(capacity) == [""] * capacity, "a breach must refuse"
            await _assert_the_slots_stay_spent(capacity)
        finally:
            release.set()
        await await_extraction_quiescence("the abandoned parses never refunded their admission slots")
        with pdf_patch(pdf_client()), patch("crawlutron_extract.extract", fast_parse("recovered")):
            assert await _time_out_capacity(capacity) == ["recovered"] * capacity, (
                "the slot did not come back when the abandoned thread ended"
            )


async def test_a_zero_in_flight_reading_does_not_prove_the_slots_came_back(monkeypatch):
    """The parse has ended and the count reads zero while its slot is still spent."""
    refuse_app_dns(monkeypatch)
    held: list[offload_mod.DocumentSlot] = []
    original_release = offload_mod.DocumentSlot.release

    def hold(slot: offload_mod.DocumentSlot) -> None:
        held.append(slot)

    capacity = document_extraction_concurrency()
    with collected_loop_failures() as loop_failures:
        with patch.object(offload_mod.DocumentSlot, "release", hold):
            with pdf_patch(pdf_client()), patch("crawlutron_extract.extract", fast_parse("kept")):
                assert await doc_mod.extract_document_text(canonical(URL)) == "kept"
        assert offload_mod.document_extraction_in_flight() == 0, "the parse never ended"
        assert not extraction_is_quiescent(), (
            "a zero parse count read as a clear gate while its refund was still withheld"
        )
        # Spend every slot the withheld refund did not: the gate's own door must then
        # refuse the next one, because a slot that was never refunded is not a free one.
        await probe_vacancy_after_a_withheld_refund(held, original_release)
        await await_extraction_quiescence("the withheld refunds never reached the gate")
        with pdf_patch(pdf_client()), patch("crawlutron_extract.extract", fast_parse("recovered")):
            assert await _time_out_capacity(capacity) == ["recovered"] * capacity, (
                "the gate never gave the refunded slots back"
            )
    assert loop_failures == [], f"an unhandled loop failure escaped the witness: {loop_failures!r}"


async def test_the_entry_assertion_fails_while_an_admission_slot_is_spent(monkeypatch):
    """The entry check reads the gate, not a parse count that drops before a refund."""
    refuse_app_dns(monkeypatch)
    held: list[offload_mod.DocumentSlot] = []
    original_release = offload_mod.DocumentSlot.release

    def hold(slot: offload_mod.DocumentSlot) -> None:
        held.append(slot)

    try:
        with patch.object(offload_mod.DocumentSlot, "release", hold):
            with pdf_patch(pdf_client()), patch("crawlutron_extract.extract", fast_parse("held")):
                assert await doc_mod.extract_document_text(canonical(URL)) == "held"
        assert offload_mod.document_extraction_in_flight() == 0, "the parse never ended"
        with pytest.raises(AssertionError, match="left an admission slot"):
            _assert_extraction_gate_is_clean()
    finally:
        for slot in held:
            original_release(slot)
    await await_extraction_quiescence("the refunded gate never read quiet")


async def test_the_quiescence_wait_holds_while_a_refund_is_withheld(monkeypatch):
    """The gate's own wait waits: it returns only once the withheld refund lands.

    A door neutered to ``await asyncio.sleep(0)`` reds this alone; the zero-count
    check in the witness beside it stays green, so nothing else sees the neuter.
    """
    refuse_app_dns(monkeypatch)
    held: list[offload_mod.DocumentSlot] = []
    original_release = offload_mod.DocumentSlot.release

    def hold(slot: offload_mod.DocumentSlot) -> None:
        held.append(slot)

    with collected_loop_failures() as loop_failures:
        with patch.object(offload_mod.DocumentSlot, "release", hold):
            with pdf_patch(pdf_client()), patch("crawlutron_extract.extract", fast_parse("held")):
                assert await doc_mod.extract_document_text(canonical(URL)) == "held"
        assert not extraction_is_quiescent(), "a withheld refund read as a quiet gate"
        # The wait starts only now: before this extraction the gate was already quiet.
        scope = TaskScope.process(
            registry=NamedRegistry("test:quiescence-wait", Count(1), Duration(1.0)),
            grace=Grace(1.0),
        )
        waiter = scope.spawn_now(stubborn_quiescence_wait)
        try:
            await _spend_turns(lambda: waiter.task.done())
            assert not waiter.task.done(), (
                "the quiescence wait returned while a refund was still withheld: it never waited"
            )
        finally:
            # The refunds go first: a stop that refuses must never strand the process gate.
            for slot in held:
                original_release(slot)
            try:
                await scope.stop(waiter, Grace(1.0))
            except ScopeRefused:
                assert extraction_is_quiescent(), (
                    "a refusing stop stranded the withheld admission slots in the process gate"
                )
        await finish(await_extraction_quiescence("the refunded gate never read quiet"), "the gate")
    assert loop_failures == [], f"an unhandled loop failure escaped the witness: {loop_failures!r}"


async def test_a_failing_vacancy_probe_returns_every_slot_it_holds(monkeypatch):
    """A probe that reds mid-way must not strand the refunds it shares with the gate."""
    refuse_app_dns(monkeypatch)
    held: list[offload_mod.DocumentSlot] = []
    original_release = offload_mod.DocumentSlot.release

    def hold(slot: offload_mod.DocumentSlot) -> None:
        held.append(slot)

    with patch.object(offload_mod.DocumentSlot, "release", hold):
        with pdf_patch(pdf_client()), patch("crawlutron_extract.extract", fast_parse("kept")):
            assert await doc_mod.extract_document_text(canonical(URL)) == "kept"
    # One slot goes to this test, so the probe's own count assert is the red it must survive.
    extra = await offload_mod.reserve_document_slot(NO_BUDGET_SECONDS)
    assert extra is not None, "the gate refused a slot beside one withheld refund"
    try:
        with pytest.raises(AssertionError, match="the gate refused a slot"):
            await probe_vacancy_after_a_withheld_refund(held, original_release)
    finally:
        extra.release()
    assert extraction_is_quiescent(), (
        "a probe that failed mid-way stranded the withheld refunds it shares with the gate"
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
    assert extraction_is_quiescent(), "the healthy path left an admission slot spent"


async def test_a_parked_submission_gives_up_at_the_configured_acquire_ceiling(monkeypatch, caplog):
    """A saturated gate refuses while every slot is still held, instead of parking forever."""
    refuse_app_dns(monkeypatch)
    monkeypatch.setattr(doc_mod, "DEFAULT_EXTRACTION_DOC_ACQUIRE_FRACTION", _SHORT_CEILING_FRACTION)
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
    monkeypatch.setattr(offload_mod, "DEFAULT_EXTRACTION_DOC_ACQUIRE_FRACTION", _SHORT_CEILING_FRACTION)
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
    monkeypatch.setattr(doc_mod, "DEFAULT_EXTRACTION_DOC_ACQUIRE_FRACTION", fraction)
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
