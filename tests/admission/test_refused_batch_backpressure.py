"""#1791: a refused admission bounds the batch instead of dispatching past it.

The sync path fabricated a grant on refusal, so twenty refusals dispatched twenty pages.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager

import pytest

from crawlutron.orchestration import resource_governor as rg
from crawlutron.runtime.pressure_sizing import kernel_admit
from crawlutron_admit import AdmissionRefused, Count, Granted, IdleReason, LaneId, Want
from tests._admission_doubles import run_sync_batch, simple_page_route
from tests._fetch_doubles import FetcherDouble

_REFUSED_PAGES = 20


class _Refusal(AbstractAsyncContextManager[Granted]):
    """A lease whose entry refuses: no grant ever materialises."""

    def __init__(self, reason: IdleReason) -> None:
        self._reason = reason

    async def __aenter__(self) -> Granted:
        raise AdmissionRefused(self._reason)

    async def __aexit__(self, *_exc: object) -> None:
        return None


def _page_calls(fetcher: FetcherDouble) -> list[str]:
    """The page fetches this batch made; robots.txt probes are not dispatches."""
    return [url for url in fetcher.calls if url.endswith("/page")]


class RefusingGovernor:
    """The one admission door refusing every want with one terminal reason."""

    def __init__(self, reason: IdleReason = IdleReason.OVERSIZE) -> None:
        self.reason = reason
        self.wants: list[Want] = []

    def admit(self, want: Want) -> AbstractAsyncContextManager[Granted]:
        self.wants.append(want)
        return _Refusal(self.reason)


@pytest.mark.parametrize("reason", [IdleReason.OVERSIZE, IdleReason.STALE])
async def test_a_refused_batch_dispatches_nothing_and_reports_every_page(monkeypatch, reason):
    """Twenty refused wants dispatch zero pages, and every page is reported.

    Kills the mutant: restore the bypass ("dispatch the head job") and the fetcher
    records 20 calls, so the batch trades backpressure for unbounded concurrency.
    """
    governor = RefusingGovernor(reason)
    rg.install_resource_governor(governor)
    fetcher = FetcherDouble(simple_page_route)

    envelope = await run_sync_batch(
        monkeypatch,
        n_urls=_REFUSED_PAGES,
        policy={"limits": {"max_depth": 0}},
        fetcher=fetcher,
    )

    assert _page_calls(fetcher) == [], f"a refused want dispatched {len(_page_calls(fetcher))} pages"
    assert len(governor.wants) >= 1, "the sync batch never consulted the kernel"
    results = envelope["results"]
    assert len(results) == _REFUSED_PAGES, "a never-dispatched page lost its result row"
    assert {result.classification for result in results} == {"admission_stalled"}
    # The verdict NAMES its reason: an OVERSIZE box is not a sensor gone STALE.
    assert {result.diagnostics["admission_refusal"] for result in results} == {reason.value}


@pytest.mark.parametrize(
    ("reason", "retryable"),
    [(IdleReason.OVERSIZE, False), (IdleReason.STALE, True)],
)
async def test_a_refusal_row_states_whether_the_same_request_can_succeed(monkeypatch, reason, retryable):
    """Every failure row carries its retry contract, not just the classification.

    Kills the mutant: without the reason mapping a stale refusal carries no
    ``retryable``, so a caller cannot tell a sensor from a permanent refusal.
    """
    rg.install_resource_governor(RefusingGovernor(reason))
    fetcher = FetcherDouble(simple_page_route)

    envelope = await run_sync_batch(
        monkeypatch,
        n_urls=3,
        policy={"limits": {"max_depth": 0}},
        fetcher=fetcher,
    )

    rows = envelope["results"]
    assert {row.diagnostics["retryable"] for row in rows} == {retryable}
    assert {row.diagnostics["error_code"] for row in rows} == {"admission_stalled"}


async def test_a_fitting_want_still_dispatches_every_page(monkeypatch):
    """The grant path is untouched: capacity that fits dispatches and renders all.

    Kills the mutant: turn every admit into a refusal row -- three pages come back
    admission_stalled and the fetcher records nothing.
    """
    fetcher = FetcherDouble(simple_page_route)

    envelope = await run_sync_batch(
        monkeypatch,
        n_urls=3,
        policy={"limits": {"max_depth": 0}},
        fetcher=fetcher,
    )

    assert len(_page_calls(fetcher)) == 3, "a fitting want must dispatch its pages"
    assert {result.classification for result in envelope["results"]} == {"rendered"}


class _OnePerGrantGovernor:
    """A saturated gate that still makes progress: one job granted per admission."""

    def __init__(self) -> None:
        self._delegate = rg.resource_governor()
        self.wants = 0

    def admit(self, want: Want) -> AbstractAsyncContextManager[Granted]:
        self.wants += 1
        general = min(want.lanes[LaneId.GENERAL].value, 1)
        heavy = min(want.lanes[LaneId.HEAVY].value, 1)
        if general + heavy < 1:
            general = 1
        return self._delegate.admit(Want.of(general=Count(general), heavy=Count(heavy)))


async def test_a_partial_grant_drains_the_batch_without_a_bypass(monkeypatch):
    """Capacity that admits one job at a time still drains, one admitted chunk per pass.

    Kills the mutant: treat a sub-want grant as a refusal -- three pages come back
    admission_stalled with nothing dispatched, so bounded capacity stops working.
    """
    governor = _OnePerGrantGovernor()
    rg.install_resource_governor(governor)
    fetcher = FetcherDouble(simple_page_route)

    envelope = await run_sync_batch(
        monkeypatch,
        n_urls=3,
        policy={"limits": {"max_depth": 0}},
        fetcher=fetcher,
    )

    assert len(_page_calls(fetcher)) == 3, "a one-at-a-time gate must still drain three pages"
    assert governor.wants == 3, "each admitted chunk needs its own want, not one bypassing grant"
    assert {result.classification for result in envelope["results"]} == {"rendered"}


async def test_the_admission_door_never_yields_a_zero_grant():
    """The kernel door raises its refusal; ``(0, 0)`` was the unconstructible state.

    Kills the mutant: restore ``yield 0, 0`` on refusal and this door returns instead
    of raising, so the caller is handed a grant the value layer calls impossible.
    """
    with pytest.raises(AdmissionRefused):
        async with kernel_admit(RefusingGovernor(), 3, 0):
            pytest.fail("a refused want yielded a grant instead of raising")
    with pytest.raises(ValueError, match="no empty Want"):
        Want.of(general=Count(0), heavy=Count(0))


@asynccontextmanager
async def _lane_less_grant(
    governor: object, want_http: int, want_browser: int
) -> AsyncGenerator[tuple[int, int], None]:
    """A gate door that grants nothing at all for a want that asked for work."""
    yield (0, 0)


async def test_a_lane_less_grant_reports_the_batch_instead_of_crashing(monkeypatch):
    """A gate granting nothing for a non-empty want reports the batch, never raises.

    Kills the mutant: restore the mid-batch raise and the response is an exception
    with the pages already dispatched stranded behind it.
    """
    monkeypatch.setattr("crawlutron.orchestration.request_pipeline.kernel_admit", _lane_less_grant)
    fetcher = FetcherDouble(simple_page_route)

    envelope = await run_sync_batch(
        monkeypatch,
        n_urls=3,
        policy={"limits": {"max_depth": 0}},
        fetcher=fetcher,
    )

    rows = envelope["results"]
    assert _page_calls(fetcher) == [], "a lane-less grant dispatched pages anyway"
    assert len(rows) == 3, "every stranded page needs its result row"
    assert {row.classification for row in rows} == {"admission_stalled"}
    assert {row.diagnostics["retryable"] for row in rows} == {True}
