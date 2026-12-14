"""Scheduler scope honesty: the host half is process-wide, the crawl half is per-instance."""

import asyncio
from dataclasses import dataclass

import pytest

import crawlutron.transport.scheduler as scheduler_mod
from crawlutron.config.settings import CrawlerSettings
from crawlutron.transport.scheduler import DomainScheduler
from crawlutron.transport.scheduler_politeness import PolitenessRegistry, politeness_registry
from crawlutron.vocabulary.taxonomy import ResultStatus
from tests._timing_harnesses import HANG_GUARD_SECONDS


@dataclass
class _Result:
    """The SchedulerResult shape every worker must hand back: status drives the
    domain-health verdict, elapsed_ms feeds the adaptive latency estimator."""

    status: ResultStatus = "success"
    elapsed_ms: int = 1


def test_the_host_half_is_shared_and_the_crawl_half_is_not():
    """Two schedulers built from identical settings agree about the HOST and disagree
    about their own crawl: cooldown, robots floor and breaker are shared; the latency
    EMA and the per-domain map are not -- the rendezvous pair below owns the gate.
    """
    settings = CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_PER_DOMAIN_CONCURRENCY": "2",
            "CRAWLUTRON_PER_DOMAIN_DELAY_MS": "500",
        }
    )
    a = DomainScheduler.from_settings(settings, global_limit=4, max_rps=0.0)
    b = DomainScheduler.from_settings(settings, global_limit=4, max_rps=0.0)

    domain = "example.com"

    # The host half: one crawl's cooldown binds the other crawl.
    a.set_domain_cooldown(domain, 10.0)
    assert domain in a.domain_cooldowns
    assert domain in b.domain_cooldowns

    # The host half: a robots floor learned by one crawl paces the other.
    a.set_domain_min_delay(domain, 5.0)
    assert a.current_delay(domain) >= 5.0
    assert b.current_delay(domain) >= 5.0

    # The host half: a trip on one crawl opens the breaker for the other. The threshold
    # is pinned from the documented default, not read off the object that enforces it.
    assert a.circuit_threshold == 5, "the default breaker threshold moved; re-pin this row"
    for _ in range(4):
        a.record_failure(domain)
    assert not b.is_circuit_open(domain)
    a.record_failure(domain)
    assert a.is_circuit_open(domain)
    assert b.is_circuit_open(domain)

    # The crawl half stays private: its own latency EMA and its own map.
    a.record_latency(domain, 1000.0)
    assert a.snapshot()[domain].ema is not None
    assert b.snapshot()[domain].ema is None, "b's own latency map learned a's observation"

    # Instance identity of the one per-domain map -- the collapse (#577) made
    # nine maps one, so the nine identity asserts became this single one.
    assert a._domain_state is not b._domain_state


def test_the_injected_table_is_the_only_one_a_scheduler_touches():
    """The ``politeness`` seam binds what it is handed; it never falls back to the singleton.

    Killer mutant: ignoring the argument and always resolving the process registry -- the
    isolated floor then lands in the global table and this row reds.
    """
    isolated = PolitenessRegistry()
    seamed = DomainScheduler(global_limit=2, per_domain_limit=2, delay_seconds=0.0, politeness=isolated)

    seamed.set_domain_min_delay("seam.test", 5.0)

    assert isolated.shared("seam.test").min_delay == pytest.approx(5.0)
    assert "seam.test" not in politeness_registry().domains(), (
        "an isolated scheduler wrote into the process table"
    )


def test_scheduler_class_docstring_declares_its_two_scopes():
    """DomainScheduler documents both halves -- what each instance owns, and the one
    process-wide table it consults; a docstring claiming per-instance-only scope reds."""
    doc = (DomainScheduler.__doc__ or "").lower()
    assert "per-crawl" in doc or "per crawl" in doc
    assert "process-wide" in doc or "process wide" in doc


def _two_instances_with_one_job_each():
    """The shared scenario for the scope pair: two per-domain_limit=1 instances,
    one job on the same domain each. Returns (a, b, jobs_a, jobs_b)."""
    settings = CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_PER_DOMAIN_CONCURRENCY": "1",
            "CRAWLUTRON_PER_DOMAIN_DELAY_MS": "0",
        }
    )
    a = DomainScheduler.from_settings(settings, global_limit=10, max_rps=0.0)
    b = DomainScheduler.from_settings(settings, global_limit=10, max_rps=0.0)
    jobs_a = [_Job(0)]
    jobs_b = [_Job(1)]
    return a, b, jobs_a, jobs_b


class _Job:
    """One queued job on the shared test domain."""

    def __init__(self, index):
        self.index = index
        self.domain = "example.com"


async def _race_both_instances(a, b, jobs_a, jobs_b, worker, timeout_seconds):
    """Run both instances' single job through ``worker`` under one timeout:
    the gather both scope tests share, parameterized so the two tests differ
    only in worker, timeout, and expectation."""
    return await asyncio.wait_for(
        asyncio.gather(
            a.run(jobs_a, worker, failed_result=lambda j, e: None),
            b.run(jobs_b, worker, failed_result=lambda j, e: None),
        ),
        timeout=timeout_seconds,
    )


async def test_concurrent_instances_allow_combined_concurrency():
    """Two schedulers with per_domain_limit=1 each allow 1 concurrent → combined 2.

    This demonstrates the scope: the per-domain gate is per-instance. A caller
    assuming a service-wide bound would observe double the rate with two requests.
    """
    a, b, jobs_a, jobs_b = _two_instances_with_one_job_each()

    # A rendezvous, not a stopwatch: the two workers must both be inside their
    # jobs at once, which only independent gates permit.
    both_running = asyncio.Barrier(2)
    success_a, success_b = _Result(), _Result()

    async def slow_worker(job):
        async with both_running:
            return success_a if job.index == 0 else success_b

    results = await _race_both_instances(a, b, jobs_a, jobs_b, slow_worker, HANG_GUARD_SECONDS)
    # run() returns job.index -> the worker's own result, not a failure fill:
    # each instance delivered exactly its worker's verdict for its own job.
    assert results[0] == {0: success_a}
    assert results[1] == {1: success_b}


async def test_a_shared_gate_mint_sinks_the_rendezvous(monkeypatch):
    """Literal mutation for the rendezvous above: minting ONE shared gate for
    both instances (the collapse #577 guards against) must break the rendezvous
    -- the second worker can never enter, so the run times out under the guard."""

    shared_gate = scheduler_mod.DomainGate(1)
    monkeypatch.setattr(scheduler_mod, "DomainGate", lambda limit: shared_gate)

    a, b, jobs_a, jobs_b = _two_instances_with_one_job_each()

    both_running = asyncio.Barrier(2)

    async def slow_worker(job):
        async with both_running:
            return _Result()

    with pytest.raises(asyncio.TimeoutError):
        await _race_both_instances(a, b, jobs_a, jobs_b, slow_worker, 0.2)
