"""The shared document-admission harness: a gate a test can saturate, and named waits."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from unittest.mock import patch

from crawlutron.runtime.resource_budget import document_extraction_concurrency
from crawlutron.transport import document as doc_mod
from crawlutron.transport import extraction_offload as offload_mod
from crawlutron_extract import Extraction
from safe_url.process_state import owner_has_state
from tests._clocks import HANG_GUARD_SECONDS, await_until
from tests._extract_stubs import fast_parse
from tests._fetcher_factories import MockResponse, dispatching_transport_client
from tests._job_harnesses import STORE_HANG_GUARD_SECONDS
from tests._policy_factories import canonical

__all__ = [
    "BREACHED_DEADLINE",
    "NO_BUDGET_SECONDS",
    "SHORT_CEILING",
    "URL",
    "await_extraction_quiescence",
    "batch",
    "doc_mod",
    "document_extraction_concurrency",
    "extraction_is_quiescent",
    "finish",
    "gated_client",
    "held_saturated_gate",
    "offload_mod",
    "pdf_client",
    "pdf_patch",
    "probe_vacancy_after_a_withheld_refund",
    "refuse_app_dns",
    "saturate",
    "saturated_submission",
    "scripted_extractor",
    "stubborn_quiescence_wait",
]

URL = "http://example.com/sample.pdf"
#: A deadline short enough to be crossed by a parse the test is still holding open.
BREACHED_DEADLINE = 0.05
#: A probe reserves with no budget: it asks whether a slot is free now, so nothing waits.
NO_BUDGET_SECONDS = 0.0
#: An acquire ceiling a parked wait crosses: the ceiling rows hold every slot in the gate.
SHORT_CEILING = "0.05"


def refuse_app_dns(monkeypatch) -> None:
    """The egress proxy owns DNS; a document fetch that resolved would be a defect."""
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "0")

    def refuse(*_args, **_kwargs):
        raise AssertionError("the document fetch must not resolve its target")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def gated_client(entered: list[int], release: asyncio.Event):
    """A transport whose answer parks until the test releases it."""

    async def handler(_request):
        entered.append(len(entered))
        await release.wait()
        return MockResponse(200, {"content-type": "application/pdf"}, b"")

    return dispatching_transport_client(handler)


def pdf_client():
    """A transport answering every hop with one short PDF body."""

    async def handler(_request):
        return MockResponse(200, {"content-type": "application/pdf"}, b"%PDF-1.4 body")

    return dispatching_transport_client(handler)


def pdf_patch(client):
    """Serve every document hop from one stand-in transport."""
    return patch("crawlutron.transport.http_client_pool.get_async_http_client", return_value=client)


def scripted_extractor(record):
    """The package extractor signature with the body delegated to ``record``."""

    def parse(
        body: bytes,
        content_type: str,
        *,
        url: str | None = None,
        limits: object = None,
        selectors: object | None = None,
    ) -> Extraction:
        del content_type, url, selectors
        return record(body, limits)

    return parse


async def saturated_submission(
    monkeypatch, submit: Callable[[], Awaitable[object]], *, finish_label: str = "the admitted extractions"
):
    """Park a full gate, run one ``submit`` while every slot is held, then drain."""
    refuse_app_dns(monkeypatch)
    capacity = document_extraction_concurrency()
    entered: list[int] = []
    release = asyncio.Event()
    with saturate(entered, release, capacity):
        admitted = batch(capacity)
        await await_until(lambda: len(entered) == capacity, "the admitted extractions never fetched")
        outcome = await submit()
        release.set()
        await finish(admitted, finish_label)
    return outcome


def saturate(entered: list[int], release: asyncio.Event, capacity: int):
    """Admit ``capacity`` documents and hold every slot at the stalled fetch."""
    assert capacity > 0, "a saturated gate needs at least one held slot"
    return pdf_patch(gated_client(entered, release))


@asynccontextmanager
async def held_saturated_gate(capacity: int) -> AsyncGenerator[tuple[asyncio.Event, Awaitable[object]]]:
    """Hold every admission slot at a stalled fetch with a fast parse for the held rows."""
    entered: list[int] = []
    release = asyncio.Event()
    with saturate(entered, release, capacity), patch("crawlutron_extract.extract", fast_parse("held")):
        holders = batch(capacity)
        await await_until(lambda: len(entered) == capacity, "the admitted holders never fetched")
        yield release, holders


def batch(count: int):
    """One submission burst, scheduled before the gate ever runs."""
    return asyncio.gather(*[doc_mod.extract_document_text(canonical(URL)) for _ in range(count)])


async def finish[T](submission: Awaitable[T], what: str) -> T:
    """Await one submission under the hang guard: a retired slot reds by name, never hangs."""
    try:
        return await asyncio.wait_for(submission, HANG_GUARD_SECONDS)
    except TimeoutError as exc:
        raise AssertionError(f"{what} never finished within the hang guard") from exc


def extraction_is_quiescent() -> bool:
    """No parse running and no slot held -- the only state a following full round may start from."""
    return not owner_has_state(offload_mod.__name__)


async def await_extraction_quiescence(what: str) -> None:
    """Wait for the gate's own quiescence door, not the parse count that drops before a refund.

    The gate's Condition is the event; the bound is a wedge guard for a worker thread
    that outlives the loop's 5 s hang guard under load, never a verdict.
    """
    await await_until(extraction_is_quiescent, what, guard=STORE_HANG_GUARD_SECONDS)


async def stubborn_quiescence_wait() -> None:
    """A quiescence wait that survives the first cancel, then settles.

    ``TaskScope.stop`` cancels before it waits, so a wait that dies on the first
    cancel never witnesses a stop that refuses; this one swallows exactly one.
    """
    swallowed = False
    while True:
        try:
            await await_extraction_quiescence("the withheld refund reached the gate")
        except asyncio.CancelledError:
            if swallowed:
                raise
            swallowed = True
            continue
        return


async def probe_vacancy_after_a_withheld_refund(
    held: list[offload_mod.DocumentSlot],
    refund: Callable[[offload_mod.DocumentSlot], None],
) -> None:
    """Spend every slot the withheld refund did not, then give every slot back.

    The refunds run in ``finally``: a red at either count assert must not strand
    the slots this probe shares with every later extraction.
    """
    capacity = document_extraction_concurrency()
    spent: list[offload_mod.DocumentSlot] = []
    withheld: offload_mod.DocumentSlot | None = None
    try:
        for _ in range(capacity - 1):
            slot = await offload_mod.reserve_document_slot(NO_BUDGET_SECONDS)
            if slot is None:
                break
            spent.append(slot)
        assert len(spent) == capacity - 1, (
            f"the gate refused a slot while its withheld refund was the only one spent: {spent!r}"
        )
        withheld = await offload_mod.reserve_document_slot(NO_BUDGET_SECONDS)
        assert withheld is None, "a withheld refund was reported as a free slot"
    finally:
        for slot in spent:
            slot.release()
        if withheld is not None:
            withheld.release()
        for slot in held:
            refund(slot)
