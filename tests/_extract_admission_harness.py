"""The shared document-admission harness: a gate a test can saturate, and named waits."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Awaitable
from unittest.mock import patch

from crawlutron.transport import document as doc_mod
from crawlutron.transport import extraction_offload as offload_mod
from safe_url.process_state import owner_has_state
from tests._clocks import HANG_GUARD_SECONDS, await_until
from tests._fetcher_factories import MockResponse, dispatching_transport_client
from tests._policy_factories import canonical

__all__ = [
    "BREACHED_DEADLINE",
    "URL",
    "await_extraction_quiescence",
    "batch",
    "extraction_is_quiescent",
    "finish",
    "gated_client",
    "pdf_client",
    "pdf_patch",
    "refuse_app_dns",
    "saturate",
]

URL = "http://example.com/sample.pdf"
#: A deadline short enough to be crossed by a parse the test is still holding open.
BREACHED_DEADLINE = 0.05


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


def saturate(entered: list[int], release: asyncio.Event, capacity: int):
    """Admit ``capacity`` documents and hold every slot at the stalled fetch."""
    assert capacity > 0, "a saturated gate needs at least one held slot"
    return pdf_patch(gated_client(entered, release))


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
    """Wait for the gate's own quiescence door, not the parse count that drops before a refund."""
    await await_until(extraction_is_quiescent, what)
