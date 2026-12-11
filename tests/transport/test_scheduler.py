"""The run queue admits, throttles and breaks circuits per domain."""

import asyncio

import pytest

from crawlutron.models.crawl_job import CrawlJob
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.crawl_task import CrawlTask
from crawlutron.models.taxonomy import Classification
from crawlutron.transport.scheduler import DomainScheduler, jittered_delay
from crawlutron.transport.scheduler_delivery import deliver_verdicts
from tests._host_assert import host_in
from tests._policy_factories import canonical
from tests._result_builders import engine_result, make_job
from tests._scheduler_doubles import engine_envelope, make_scheduler, ok_worker, trip_circuit
from tests._timing_harnesses import recorder


class _LaunchFault(Exception):
    """What a strategy raises when it cannot start: an ``Exception`` by definition."""


class _Interrupt(BaseException):
    """A non-``Exception`` escape shaped like cancellation without being it."""


def _adaptive_scheduler() -> DomainScheduler:
    return make_scheduler(
        global_limit=2,
        delay_seconds=1.0,
        adaptive=True,
        adaptive_min_delay=0.5,
        adaptive_max_delay=30.0,
        adaptive_latency_factor=1.0,
    )


class TestScheduler:
    @staticmethod
    def _cooled_rig(monkeypatch, *, window: float):
        """The injected-clock cooldown rig: recorder, mutable clock, a scheduler
        with a stamped example.com debt, and one job on that domain."""
        sleeps = recorder(monkeypatch)
        now = [1000.0]
        scheduler = make_scheduler(delay_seconds=0.05, clock=lambda: now[0])
        scheduler.set_domain_cooldown("example.com", window)
        return sleeps, now, scheduler, make_job(0, "http://example.com/")

    def test_jitter_in_range(self):
        scheduler = make_scheduler(global_limit=5, per_domain_limit=3, delay_seconds=1.0)
        base = scheduler._delay_seconds
        delays = [jittered_delay(base) for _ in range(50)]
        assert all(0.7 <= d <= 1.3 for d in delays), delays
        # A zero base must not sleep at all, whatever the jitter draws. This branch is the reason the band is
        # not applied unconditionally.
        assert jittered_delay(0.0) == 0.0

    def test_set_domain_cooldown_keeps_the_record_live_for_the_window(self):
        """A fresh cooldown parks the domain for (just under) the declared
        window on the injected clock -- behavior, not a wall-time stamp pin."""
        now = [1000.0]
        scheduler = make_scheduler(
            global_limit=5, per_domain_limit=3, delay_seconds=0.1, clock=lambda: now[0]
        )
        scheduler.set_domain_cooldown("example.com", 5.0)
        scheduler.purge_expired()
        assert host_in(scheduler.domain_cooldowns, "example.com")
        # Still standing at window-1; gone at window+1 (the purge is the
        # public door for "is the debt still owed").
        now[0] += 4.0
        scheduler.purge_expired()
        assert host_in(scheduler.domain_cooldowns, "example.com")
        now[0] += 2.0
        scheduler.purge_expired()
        assert not host_in(scheduler.domain_cooldowns, "example.com")

    async def test_cooldown_naps_only_the_remaining_window(self, monkeypatch):
        """A cooldown's park is the REMAINING duration on the one clock, and a
        served cooldown requests no nap at all (#580): stamp and read share the
        injected clock, so no wall-clock step can bend the wait either way."""
        sleeps, now, scheduler, job = self._cooled_rig(monkeypatch, window=0.3)
        now[0] += 0.15  # half the window elapsed before the batch fires

        async def worker(ran_job: CrawlJob) -> EngineCrawlResult:
            return engine_result(ran_job.url.raw, "rendered")

        results = await scheduler.run([job], worker, failed_result=engine_envelope)
        assert results is not None and results[0].status == "success"
        # Each park reads the remaining window on the ONE clock (F2 double-check).
        naps = [d for d in sleeps.delays if d >= 0.1]
        assert naps == [pytest.approx(0.15, abs=1e-9)] * len(naps) and naps, (
            "the park must be the remaining window on the ONE clock, not a "
            f"re-derivation from another family: {sleeps.delays}"
        )

        # Served: the same domain re-fires with no cooldown debt left. The
        # recorder accumulates across runs, so compare against the snapshot.
        before = len(sleeps.delays)
        now[0] += 1.0
        results = await scheduler.run([job], worker, failed_result=engine_envelope)
        served = results is not None and results[0].status == "success"
        assert served and not any(d >= 0.1 for d in sleeps.delays[before:]), (
            f"an elapsed cooldown requested a nap: {sleeps.delays[before:]}"
        )

    async def test_cooldown_delay_applied_to_domain(self, monkeypatch):
        """A domain in cooldown must have the cooldown awaited before the worker. Asserted on the *request*,
        not the wall time -- and on the INJECTED clock, so the window cannot decay while the worker spins
        up (the real monotonic clock made the 90% floor a timing race under xdist).
        """
        sleeps, now, scheduler, job = self._cooled_rig(monkeypatch, window=0.3)

        async def worker(ran_job: CrawlJob) -> EngineCrawlResult:
            assert sleeps.requests_over(0.27), (
                "the worker ran before the domain cooldown was awaited; the "
                f"recorded sleep requests were {sleeps.delays}"
            )
            return engine_result(ran_job.url.raw, "rendered")

        # The delivery channel decides the return: with no sink, ``run`` hands back the index-keyed mapping
        # (the docstring's "otherwise" branch).
        results = await scheduler.run([job], worker, failed_result=engine_envelope)
        assert results is not None
        assert results[0].status == "success"
        assert sleeps.requests_over(0.27), (
            f"no cooldown sleep was requested at all (requests: {sleeps.delays})"
        )

    async def test_run_returns_results_keyed_by_job_index(self):
        scheduler = make_scheduler(global_limit=2)
        jobs = [make_job(i, f"http://example.com/{i}") for i in range(3)]
        results = await scheduler.run(jobs, ok_worker, failed_result=engine_envelope)
        assert results is not None
        # Run reports a job.index -> result mapping so callers align each result with its own job regardless
        # of completion order.
        assert sorted(results) == [0, 1, 2]
        assert [results[i].normalized_url for i in sorted(results)] == [
            canonical(f"http://example.com/{i}") for i in range(3)
        ]

    async def test_delay_applied_between_same_domain_jobs(self, monkeypatch):
        """#577: same-domain fires are SPACED, not staggered once.

        The first fire waits nothing and the second waits one jittered delay --
        the old herd requested two copies of the delay and fired together.
        """
        sleeps = recorder(monkeypatch)
        now = [0.0]
        scheduler = make_scheduler(
            delay_seconds=0.1, adaptive=False, clock=lambda: now[0], sleep=sleeps.sleep
        )
        jobs = [make_job(0, "http://example.com/a"), make_job(1, "http://example.com/b")]
        results = await scheduler.run(jobs, ok_worker, failed_result=engine_envelope)
        assert results is not None
        # The recorded sleep is the jitter draw minus elapsed real time between
        # reservations; the frozen clock pins the residual to the draw.
        spacing = sleeps.in_range(0.08, 0.12)
        assert len(spacing) == 1, f"one spaced fire past the free first fire, saw {sleeps.delays}"


class TestAdaptiveThrottling:
    def test_delay_starts_at_configured_value_without_latency(self):
        s = make_scheduler(global_limit=2, delay_seconds=1.0, adaptive=True)
        # No latency observed yet -> adaptive delay equals the configured fixed delay.
        assert s.current_delay("example.com") == 1.0

    def test_delay_increases_after_slow_response(self):
        s = _adaptive_scheduler()
        s.record_latency("example.com", 5000)  # 5s latency
        d = s.current_delay("example.com")
        assert d > 1.0
        assert d <= 30.0

    def test_delay_floors_after_fast_response(self):
        s = _adaptive_scheduler()
        s.record_latency("example.com", 50)  # 50ms latency
        assert s.current_delay("example.com") == 0.5

    def test_disabled_adaptive_ignores_latency(self):
        s = make_scheduler(global_limit=2, delay_seconds=1.0, adaptive=False)
        s.record_latency("example.com", 5000)
        assert s.current_delay("example.com") == 1.0

    def test_latency_ema_smooths(self):
        s = make_scheduler(
            global_limit=2,
            delay_seconds=0.0,
            adaptive=True,
            adaptive_min_delay=0.0,
            adaptive_max_delay=100.0,
            adaptive_latency_factor=1.0,
            adaptive_smoothing=0.5,
        )
        s.record_latency("example.com", 1000)  # -> ~1.0s
        first = s.current_delay("example.com")
        s.record_latency("example.com", 100)  # -> EMA (1000+100)/2 = 550ms -> 0.55s
        second = s.current_delay("example.com")
        assert abs(first - 1.0) < 1e-6
        assert abs(second - 0.55) < 1e-6


class TestObservedLatencyCrossesPipelines:
    """Both result shapes must feed the estimator, through one attribute.

    The scheduler once read ``diagnostics["runtime"]``, which only the crawl
    model carries -- so render pipeline latencies were silently dropped.
    """

    @staticmethod
    def _rendered_result(elapsed_ms: int):
        from crawlutron.models.crawl_result import CrawlResult
        from crawlutron.models.result_factory import terminal_attempt

        return CrawlResult(
            url=canonical("https://example.com/x"),
            attempt=terminal_attempt(
                strategy=None,
                status="success",
                classification=Classification.rendered,
                elapsed_ms=elapsed_ms,
                error=None,
            ),
            final_url=canonical("https://example.com/x"),
            html=None,
            text=None,
            attempts=1,
            domain="example.com",
        )

    @staticmethod
    def _crawled_result(elapsed_ms: int):
        from crawlutron.models.crawl_strategy_attempt import CrawlStrategyAttempt
        from crawlutron.models.result_factory import build_engine_result

        return build_engine_result(
            original_url="https://example.com/x",
            normalized_url=canonical("https://example.com/x"),
            final_url=canonical("https://example.com/x"),
            attempt=CrawlStrategyAttempt(
                strategy="HTTP_DECLARED_CRAWLER",
                status="success",
                classification=Classification.rendered,
                http_status=200,
                content_type="text/html",
                elapsed_ms=elapsed_ms,
            ),
            http_status=200,
            diagnostics={"runtime": {"elapsed_ms": elapsed_ms}},
        )

    @pytest.mark.parametrize("build_result", [_rendered_result, _crawled_result], ids=["render", "crawl"])
    def test_latency_reaches_the_estimator_from_either_pipeline(self, build_result):
        s = _adaptive_scheduler()
        s._record_result_health("example.com", build_result(1000))
        assert abs(s.current_delay("example.com") - 1.0) < 1e-6

    @pytest.mark.parametrize("build_result", [_rendered_result, _crawled_result], ids=["render", "crawl"])
    def test_a_result_with_no_observation_leaves_the_delay_alone(self, build_result):
        s = _adaptive_scheduler()
        s._record_result_health("example.com", build_result(0))
        # Same baseline the sibling test asserts for an unlearned domain: the configured fixed delay,
        # unchanged because nothing was observed.
        assert s.current_delay("example.com") == 1.0


class TestCircuitBreakerSpillsOnResult:
    """With ``on_result`` set, an open circuit must spill the failed envelope through it.

    Writing ``results[index]`` in that mode is ``None`` -> TypeError, swallowed
    by ``return_exceptions=True`` -> the URL silently vanishes.
    """

    async def test_open_circuit_spills_via_on_result(self, monkeypatch):
        recorder(monkeypatch)  # the park a 429 takes; zero wall clock
        scheduler = make_scheduler(
            global_limit=2,
            circuit_threshold=3,
            circuit_cooldown_base=60.0,
        )
        # Trip the breaker by hitting the consecutive-failure threshold.
        trip_circuit(scheduler, "example.com")
        assert scheduler.is_circuit_open("example.com")

        spilled: list[tuple[int, EngineCrawlResult]] = []

        async def on_result(index: int, result: EngineCrawlResult) -> None:
            spilled.append((index, result))

        async def worker(job: CrawlTask) -> EngineCrawlResult:
            raise AssertionError("worker must not run while the circuit is open")

        job = CrawlTask(
            index=0,
            original_url="http://example.com/",
            normalized_url=canonical("http://example.com/"),
        )
        # The delivery channel decides the return: with no sink, ``run`` hands back the index-keyed mapping
        # (the docstring's "otherwise" branch).
        returned = await scheduler.run([job], worker, on_result=on_result, failed_result=engine_envelope)

        assert returned is None, "on_result mode must return None"
        assert len(spilled) == 1, f"expected 1 spilled result, got {len(spilled)}"
        index, result = spilled[0]
        assert index == 0
        assert result.status == "failed", result
        assert result.classification == "circuit_breaker_open", result
        assert result.error == "circuit_breaker_open", result
        assert result.diagnostics.get("circuit_breaker") is True, result.diagnostics


class TestAnInterruptBelongsToTheCaller:
    """Interruption is not a page verdict and must reach the caller unchanged.

    Classified, a ``CancelledError`` reads as ``network_error`` -- transient, so a
    retry-honoring frontier re-queues the interrupted URL forever.
    """

    async def test_a_cancelled_worker_propagates_instead_of_becoming_a_result(self):
        scheduler = make_scheduler()
        spilled: list[tuple[int, EngineCrawlResult]] = []

        async def on_result(index: int, result: EngineCrawlResult) -> None:
            spilled.append((index, result))

        async def cancelled(job: CrawlJob) -> EngineCrawlResult:
            raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await scheduler.run(
                [make_job(0, "http://example.com/")],
                cancelled,
                on_result=on_result,
                failed_result=engine_envelope,
            )

        assert spilled == [], f"an interruption was reported as a page verdict: {spilled}"


class TestAnEscapeNeverStarvesASiblingVerdict:
    """A BaseException is not a page verdict, and it is not a sibling's either.

    Cancel-like escapes belong to the caller, but the batch's remaining envelopes
    must be delivered before the escape surfaces (#2098).
    """

    async def test_a_worker_escape_leaves_a_sibling_exception_envelope_intact(self):
        """QUIET pin: gather settles every job first, so a worker's escape cannot
        starve a sibling ``Exception`` of its envelope."""
        scheduler = make_scheduler()
        spilled: list[tuple[int, str]] = []

        async def on_result(index: int, result: EngineCrawlResult) -> None:
            spilled.append((index, result.status))

        async def escaping(job: CrawlJob) -> EngineCrawlResult:
            if job.index == 0:
                raise _Interrupt("worker escape")
            raise _LaunchFault("browser launch failed")

        jobs = [make_job(0, "http://example.com/a"), make_job(1, "http://example.com/b")]
        with pytest.raises(_Interrupt):
            await scheduler.run(jobs, escaping, on_result=on_result, failed_result=engine_envelope)

        assert spilled == [(1, "failed")], f"the sibling's envelope was lost: {spilled}"

    async def test_the_verdict_loop_holds_an_escape_until_the_rest_of_the_batch_delivers(self):
        """The escape sits between two undelivered verdicts: an immediate
        re-raise loses index 2, and a reversed walk flips the delivered order."""
        jobs = [
            make_job(0, "http://example.com/a"),
            make_job(1, "http://example.com/b"),
            make_job(2, "http://example.com/c"),
        ]
        outcomes: list[object] = [_LaunchFault("first"), _Interrupt("escape"), _LaunchFault("last")]
        spilled: list[tuple[int, str]] = []
        escaped: list[BaseException] = []

        async def deliver(index: int, result: EngineCrawlResult) -> None:
            spilled.append((index, result.status))

        with pytest.raises(_Interrupt):
            await deliver_verdicts(jobs, outcomes, deliver, set(), engine_envelope, escaped)

        assert spilled == [(0, "failed"), (2, "failed")], f"the loop stopped at the escape: {spilled}"
        assert len(escaped) == 1, f"the escape must be held once, not lost or duplicated: {escaped}"

    async def test_a_sink_escape_is_reraised_after_the_batch_delivers(self):
        """RED (#2098): the sink's escape is not a verdict to swallow. Every job's
        envelope still reaches the sink, and the escape surfaces afterwards."""
        scheduler = make_scheduler()
        spilled: list[tuple[int, str]] = []

        async def interrupting_sink(index: int, result: EngineCrawlResult) -> None:
            spilled.append((index, result.status))
            if index == 0:
                raise _Interrupt("sink escape")

        jobs = [make_job(0, "http://example.com/a"), make_job(1, "http://example.com/b")]
        with pytest.raises(_Interrupt):
            await scheduler.run(jobs, ok_worker, on_result=interrupting_sink, failed_result=engine_envelope)

        assert spilled == [(0, "success"), (1, "success")], (
            f"an escape cost a sibling its delivery: {spilled}"
        )


class TestADeadJobStillReachesTheSink:
    """Every worker ``Exception`` owes its caller a verdict on the ``on_result`` channel."""

    async def test_a_launch_fault_is_a_delivered_failure(self):
        scheduler = make_scheduler()
        spilled: list[tuple[int, EngineCrawlResult]] = []

        async def on_result(index: int, result: EngineCrawlResult) -> None:
            spilled.append((index, result))

        async def dead_launcher(job: CrawlJob) -> EngineCrawlResult:
            raise _LaunchFault("browser launch failed")

        returned = await scheduler.run(
            [make_job(0, "http://example.com/")],
            dead_launcher,
            on_result=on_result,
            failed_result=engine_envelope,
        )

        assert returned is None, "on_result mode must return None"
        assert len(spilled) == 1, f"the dead URL vanished from the sink: {spilled}"
        index, result = spilled[0]
        assert index == 0
        assert result.status == "failed", result
        assert result.classification == "network_error", result

    async def test_a_dead_seed_and_a_live_seed_both_reach_the_sink(self):
        """A partial batch keeps the failure visible beside the success."""
        scheduler = make_scheduler()
        spilled: list[tuple[int, EngineCrawlResult]] = []

        async def on_result(index: int, result: EngineCrawlResult) -> None:
            spilled.append((index, result))

        async def half_dead(job: CrawlJob) -> EngineCrawlResult:
            if job.index == 0:
                raise _LaunchFault("browser launch failed")
            return await ok_worker(job)

        jobs = [make_job(0, "http://example.com/a"), make_job(1, "http://example.com/b")]
        await scheduler.run(jobs, half_dead, on_result=on_result, failed_result=engine_envelope)

        verdicts = dict(spilled)
        assert set(verdicts) == {0, 1}, f"both indices owe a verdict, got {verdicts}"
        assert verdicts[0].status == "failed", verdicts[0]
        assert verdicts[1].status == "success", verdicts[1]


class TestSchedulerDomainState:
    def test_scheduler_domain_cooldowns(self):
        scheduler = make_scheduler()
        scheduler.set_domain_cooldown("example.com", 10)
        cooldowns = scheduler.domain_cooldowns
        assert isinstance(cooldowns, dict)
        assert host_in(cooldowns, "example.com")
