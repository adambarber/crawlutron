"""Cross-crawl politeness: one host's rate and breaker belong to the process.

Each row drives two real pipelines over one host, so the only state that can carry
the trip or the floor from the first to the second is the shared table.
"""

from __future__ import annotations

import asyncio

import pytest

from crawlutron.transport.scheduler_politeness import DomainPoliteness, politeness_registry
from tests._crawl_runners import crawled_results

HOST = "paced.test"
OTHER_HOST = "elsewhere.test"
FAILING = {"/": (503, "<html>busy</html>", "text/html")}
HEALTHY = {"/": (200, "<html>fine</html>", "text/html")}
ROBOTS_FLOOR = {
    "/robots.txt": (200, "User-agent: *\nCrawl-delay: 5\n", "text/plain"),
    "/": (200, "<html><a href='/next'>n</a></html>", "text/html"),
    "/next": (200, "<html>n</html>", "text/html"),
}
TRIP_BUDGET = 8


def _shared(host: str) -> DomainPoliteness:
    """The process-wide record for ``host`` -- the table under test, read as any crawl reads it."""
    return politeness_registry().shared(host)


def _stub_sleep(monkeypatch) -> list[float]:
    """Record every nap and return at once: a row bills dials and naps, never elapsed seconds."""
    naps: list[float] = []

    async def _nap(delay: float) -> None:
        naps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _nap)
    return naps


async def test_one_hosts_breaker_trips_across_two_crawls(monkeypatch):
    """A crawl that trips the host's breaker must stop the NEXT crawl dialing it.

    Killer mutant: minting a per-scheduler table leaves the second crawl's dial ledger
    non-empty, and a trip on one host must not park an unrelated host (the control).
    """
    _stub_sleep(monkeypatch)
    for _ in range(TRIP_BUDGET):
        await crawled_results(FAILING, url=f"http://{HOST}/")
        if _shared(HOST).circuit_open_until is not None:
            break
    charged = _shared(HOST).failures
    assert _shared(HOST).circuit_open_until is not None, (
        f"{TRIP_BUDGET} failing crawls left {HOST}'s breaker closed ({charged} failures charged)"
    )

    parked_dials: list[str] = []
    await crawled_results(HEALTHY, url=f"http://{HOST}/", calls=parked_dials)
    # A robots fetch for the same origin is not a page dial: only the page counts.
    page_dials = [dialed for dialed in parked_dials if not dialed.endswith("/robots.txt")]
    assert page_dials == [], f"the second crawl re-dialed a tripped host: {page_dials}"

    other_dials: list[str] = []
    await crawled_results(HEALTHY, url=f"http://{OTHER_HOST}/", calls=other_dials)
    assert other_dials.count(f"http://{OTHER_HOST}/") == 1, f"a sibling host lost its dial: {other_dials}"


async def test_a_floor_learned_by_one_crawl_paces_the_next(monkeypatch):
    """A robots Crawl-delay committed by one crawl must pace the NEXT crawl of that host.

    Killer mutant: a per-scheduler table leaves the shared floor at 0, so the second
    crawl dials on its own schedule instead of waiting out the host's delay.
    """
    naps = _stub_sleep(monkeypatch)
    await crawled_results(ROBOTS_FLOOR, url=f"http://{HOST}/", limits={"max_depth": 1})

    assert _shared(HOST).min_delay == pytest.approx(5.0), (
        f"the crawl that read robots left the shared floor at {_shared(HOST).min_delay}"
    )
    naps.clear()
    await crawled_results(HEALTHY, url=f"http://{HOST}/")
    # The floor is 5 s; adaptive spacing can add a term, so the band only excludes the
    # settings default's 0.6 s ceiling and a runaway past the floor's own high edge.
    waited = max(naps, default=0.0)
    assert 2.0 < waited < 12.0, f"the second crawl waited outside the floor's band: naps={naps}"
