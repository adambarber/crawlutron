"""Cross-crawl politeness: one host's rate and breaker belong to the process.

Each row drives two real pipelines over one host, so the only state that can carry
the trip or the floor from the first to the second is the shared table.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from crawlutron.transport.scheduler import DomainScheduler
from crawlutron.transport.scheduler_pacing import MAX_COOLDOWN_WAIT
from crawlutron.transport.scheduler_politeness import (
    DomainPoliteness,
    PolitenessRegistry,
    politeness_registry,
)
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
#: The robots Crawl-delay this fixture serves, and the low edge of the pacing jitter
#: band: a nap below their product means the second crawl never met the host floor.
FLOOR = 5.0
JITTER_LOW = 0.8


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
    # One-sided: a floor is a minimum and adaptive spacing adds an unpinned term, so the
    # edge the mutant crosses is the only one asserted (a per-crawl default is 0.6 s).
    waited = max(naps, default=0.0)
    assert waited >= FLOOR * JITTER_LOW, f"the second crawl ignored the host floor: naps={naps}"


def test_a_recovered_hosts_failure_recollection_expires():
    """A failure count is recollection, not a claim: past the horizon it is purgeable.

    Killer mutant: ``pending`` returning ``failures > 0`` alone -- the record then survives
    every purge and the second assertion reds. Both horizon edges are pinned as literals.
    """
    record = DomainPoliteness()
    record.charge_failure(now=100.0, threshold=5, base=1.0, cooldown_max=4.0)
    assert record.failures == 1, record.failures
    assert record.circuit_open_until is None, "one failure below the threshold tripped"

    assert record.live(now=400.0), "a fresh failure was already purged"
    assert not record.live(now=400.001), "a stale failure kept the record"


def test_a_learned_floor_survives_another_crawls_purge():
    """A floor learned inside the retention horizon outlives any crawl's purge.

    Killer mutant: dropping the floor arm from ``DomainPoliteness.live`` -- the
    floored record is purged as inert and the floor is lost.
    """
    registry = PolitenessRegistry()
    keep = registry.shared("keep.test")
    keep.min_delay = 5.0
    keep.floor_stamp = 100.0
    registry.shared("idle.test")

    # 100 + 300 (the pinned retention) - 1: inside the horizon, so the floor still holds.
    registry.purge(now=399.0)

    assert registry.domains() == ("keep.test",), registry.domains()


def test_one_crawls_knob_cannot_evict_another_crawls_floor():
    """The table's horizon is its own constant, never the purging crawl's knob.

    Killer mutant: ``purge_expired`` passing this instance's breaker cooldown as the
    horizon -- a 5 s-configured crawl then evicts a floor a longer-lived crawl obeys.
    """
    impatient = DomainScheduler(global_limit=4, per_domain_limit=4, delay_seconds=0.0, circuit_cooldown=5.0)
    record = _shared(HOST)
    record.min_delay = 300.0
    record.floor_stamp = time.monotonic() - 200.0  # inside 300 s, outside the 5 s knob

    impatient.purge_expired()

    assert _shared(HOST).min_delay == pytest.approx(300.0), (
        "a short-cooldown crawl's purge evicted a floor another crawl obeys"
    )


def test_a_foreign_clock_cannot_purge_the_shared_table():
    """A scheduler on its own clock reclaims only what its own clock stamped.

    Killer mutant: dropping the clock filter from ``purge`` -- a fake clock reading far
    ahead then sees the process clock's floor as ancient and empties the shared table.
    """
    process_clock = DomainScheduler(global_limit=4, per_domain_limit=4, delay_seconds=0.0)
    process_clock.set_domain_min_delay(HOST, 300.0)
    ahead = DomainScheduler(global_limit=4, per_domain_limit=4, delay_seconds=0.0, clock=lambda: 1e9)

    ahead.purge_expired()

    assert HOST in politeness_registry().domains(), "a fake-clock crawl emptied the shared table"

    ahead.purge_expired()

    assert HOST in politeness_registry().domains(), "a fake-clock crawl emptied the shared table"


def test_a_stale_floor_never_hides_a_live_window():
    """A floor older than the window must not make a pending record look dead.

    Killer mutant: ``live`` dropping its ``pending()`` call -- the record is purged while
    it still owes an unexpired cooldown, breaker window, or fire slot.
    """
    registry = PolitenessRegistry()
    record = registry.shared("busy.test")
    record.min_delay = 5.0
    record.floor_stamp = 100.0
    record.cooldown_until = 1500.0

    assert record.live(now=1000.0), "a live cooldown was reported dead"
    registry.purge(now=1000.0)

    assert registry.domains() == ("busy.test",), registry.domains()


def test_a_rival_clock_cannot_purge_a_record_it_did_not_stamp():
    """The purge runs on ONE crawl's clock against a table every crawl stamps.

    Killer mutant: purging on ``now`` alone -- a scheduler built with a fake or offset
    clock (tests do exactly that) empties every live record another crawl is obeying.
    """
    registry = PolitenessRegistry()
    registry.shared("future.test").cooldown_until = 1e6

    registry.purge(now=0.0)

    assert registry.domains() == ("future.test",), "a rival clock's purge emptied the table"


def test_a_refused_robots_value_never_restamps_a_learned_floor():
    """Junk installs nothing and must not keep a learned floor alive.

    Killer mutant: ``clamped_floor`` answering with the standing floor for junk, so a
    caller re-committing ``inf`` restamps and the floor never ages out.
    """
    now = [100.0]
    scheduler = DomainScheduler(global_limit=4, per_domain_limit=4, delay_seconds=0.0, clock=lambda: now[0])
    scheduler.set_domain_min_delay(HOST, 5.0)
    now[0] = 900.0

    scheduler.set_domain_min_delay(HOST, float("inf"))

    record = _shared(HOST)
    assert record.floor_stamp == 100.0, "a refused value restamped the floor"
    assert record.min_delay == pytest.approx(5.0), record.min_delay


def test_a_re_committed_floor_restamps_instead_of_ageing_out():
    """Every admitted batch re-commits robots; the stamp must follow each commit.

    Killer mutant: stamping only when the floor rises -- an actively crawled host's
    stamp ages out and the purge drops a floor the host still obeys.
    """
    now = [100.0]
    scheduler = DomainScheduler(global_limit=4, per_domain_limit=4, delay_seconds=0.0, clock=lambda: now[0])
    scheduler.set_domain_min_delay(HOST, 5.0)
    now[0] = 700.0
    scheduler.set_domain_min_delay(HOST, 5.0)

    record = _shared(HOST)
    assert record.floor_stamp == 700.0, "the re-committed floor kept its first stamp"
    assert record.live(now=1000.0), "a re-committed floor aged out anyway"


def test_a_floor_learned_before_the_horizon_is_stale():
    """A floor older than the retention horizon is stale: robots rules change.

    Killer mutant: the floor arm ignoring ``floor_stamp`` (``min_delay > 0`` alone) --
    a 300 s Crawl-delay binds every later crawl for the process lifetime.
    """
    registry = PolitenessRegistry()
    learned = registry.shared("stale.test")
    learned.min_delay = 300.0
    learned.floor_stamp = 100.0

    registry.purge(now=100.0 + MAX_COOLDOWN_WAIT + 1.0)

    assert registry.domains() == (), registry.domains()
