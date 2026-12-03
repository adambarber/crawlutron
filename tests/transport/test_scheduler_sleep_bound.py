"""Every computed nap is bounded: a legal tiny ``max_rps`` cannot sleep for years."""

from __future__ import annotations

import asyncio

from crawlutron.transport.scheduler import DomainScheduler
from crawlutron.transport.scheduler_pacing import MAX_COOLDOWN_WAIT
from tests._result_builders import make_job
from tests._scheduler_doubles import engine_envelope, make_scheduler, ok_worker

_BURST = 5


def _naps_for(max_rps: float) -> list[float]:
    """Naps the public run door owes once the bucket's burst is spent."""
    naps: list[float] = []

    async def sleep(delay: float) -> None:
        naps.append(delay)

    scheduler: DomainScheduler = make_scheduler(max_rps=max_rps, clock=lambda: 0.0, sleep=sleep)
    jobs = [make_job(index, f"http://paced.test/{index}") for index in range(_BURST + 1)]
    asyncio.run(scheduler.run(jobs, ok_worker, failed_result=engine_envelope))
    return naps


def test_a_tiny_legal_rate_is_bounded_by_the_shared_nap_ceiling() -> None:
    """1e-9 rps is a legal policy value and it means "one per 31 years"; the nap
    is capped at the same ceiling every other cooldown nap uses."""
    naps = _naps_for(1e-9)
    assert len(naps) == 1, naps
    assert naps[0] == MAX_COOLDOWN_WAIT, naps[0]


def test_a_slow_but_sane_rate_keeps_its_own_gap() -> None:
    """The cap must not distort a rate whose real gap is already under it."""
    assert _naps_for(0.01) == [100.0]


def test_a_fast_rate_owes_only_its_own_short_gap() -> None:
    """Past the burst the debt is one token, so the nap is 1/rate -- never capped."""
    assert _naps_for(50.0) == [0.02]
