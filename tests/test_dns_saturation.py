"""A saturated resolver refuses fast; it never queues the request path. A RUNNING getaddrinfo cannot be
cancelled -- the thread stays occupied.
"""

import asyncio
import threading
import time

import pytest

import crawlutron.transport.pinned_dns as pt
from tests._clocks import HANG_GUARD_SECONDS
from tests._fetcher_factories import ParkedResolver
from tests._timing_harnesses import await_until


@pytest.fixture(autouse=True)
def _hermetic_registry(monkeypatch, request):
    """No resolver future may outlive the test that opened it.

    The double observes submissions and attributes them to their opener, so a
    leftover is reported with the opener's name, never as the running test's.
    """
    from tests._fetcher_factories import dns_resolutions, wait_resolutions_settled, wait_until

    dns_resolutions(monkeypatch)
    wait_resolutions_settled("a prior test leaked registered DNS futures", timeout=15.0)
    wait_until(
        lambda: pt.dns_in_flight_resolves() == 0,
        "a prior test leaked registered DNS futures",
        timeout=15.0,
    )
    yield
    wait_until(
        lambda: pt.dns_in_flight_resolves() == 0,
        f"{request.node.nodeid} leaked registered DNS futures",
    )


def test_a_saturated_resolver_fails_fast(monkeypatch):
    """When every resolver worker is inside a live resolve, a new resolve must
    raise the classifiable ResolverBudgetExceeded in ~no time, NOT queue the
    full budget behind uncancellable threads."""
    parked = ParkedResolver(monkeypatch)
    parked.occupy(pt, pt.DNS_WORKERS)
    # The refusal is a pre-submit decision, so it is a fail-fast property:
    # run it under a hang guard, not a stopwatch.
    with pytest.raises(pt.ResolverBudgetExceeded, match="saturated"):
        await_guarded(lambda: pt.bounded_addrinfo("victim.test"))
    parked.release(pt)


def await_guarded(work):
    """Run a synchronous call on a thread and wait for its own completion signal.

    No deadline to bet against: a not-yet-scheduled thread is indistinguishable
    from a queued one, so the verdict is the Event set after ``work()`` returns.
    """
    outcome = {}
    finished = threading.Event()

    def runner():
        try:
            outcome["value"] = work()
        except BaseException as exc:  # re-raised in the caller below
            outcome["error"] = exc
        finally:
            finished.set()

    worker = threading.Thread(target=runner, daemon=True)
    worker.start()
    assert finished.wait(HANG_GUARD_SECONDS), (
        "the guarded call did not finish: it queued behind an uncancellable thread"
    )
    worker.join()
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def test_await_guarded_waits_out_work_that_outlives_the_retired_ceiling():
    """Progressing work is waited for, never declared a hang.

    Mutant killer: restoring ``join(timeout=1.0)`` plus the is_alive assert reds
    this row, because the release lands at 1.1s.
    """
    release = threading.Event()

    def slow_but_finishing():
        release.wait()
        return "done"

    def releaser():
        threading.Event().wait(1.1)  # a real wait, untouched by fast_sleeps
        release.set()

    threading.Thread(target=releaser, daemon=True).start()
    assert await_guarded(slow_but_finishing) == "done"


def test_await_guarded_fails_by_name_instead_of_hanging(monkeypatch):
    """A call that never returns reds with the named verdict, not a session hang.

    Mutant killer: dropping the wait (join alone) leaves this row hanging to
    the global timeout instead of naming the queued call.
    """
    import tests.test_dns_saturation as this_module

    monkeypatch.setattr(this_module, "HANG_GUARD_SECONDS", 0.05)
    release = threading.Event()
    try:
        with pytest.raises(AssertionError, match="did not finish"):
            await_guarded(release.wait)
    finally:
        release.set()


def test_the_submit_observer_installs_once(monkeypatch):
    """Two installs in one test never stack wrappers: the second is a no-op.

    Mutant killer: dropping the identity guard wraps the observer in itself.
    """
    import concurrent.futures

    from tests._fetcher_factories import dns_resolutions

    dns_resolutions(monkeypatch)
    first = concurrent.futures.ThreadPoolExecutor.submit
    dns_resolutions(monkeypatch)
    assert concurrent.futures.ThreadPoolExecutor.submit is first


def test_a_leftover_registration_is_charged_to_its_opener(monkeypatch):
    """A leftover names the thread that registered it, never the running test.

    Mutant killer: dropping the opener capture leaves '?' in the message.
    """
    import concurrent.futures

    from tests._fetcher_factories import (
        dns_resolutions,
        record_resolution,
        resolution_finished,
        wait_resolutions_settled,
    )

    dns_resolutions(monkeypatch)
    leaked: concurrent.futures.Future[None] = concurrent.futures.Future()

    def leaking_worker():
        record_resolution(leaked)

    worker = threading.Thread(target=leaking_worker)
    worker.start()
    worker.join()
    try:
        with pytest.raises(AssertionError, match="leaking_worker"):
            wait_resolutions_settled("a prior test leaked registered DNS futures", timeout=0.05)
    finally:
        resolution_finished(leaked)


def test_the_accounting_door_reports_live_resolves():
    """Below saturation the resolve path is unchanged, and the chokepoint's own
    accounting starts at zero: no in-flight resolve, no saturation verdict."""
    assert pt.dns_in_flight_resolves() == 0


def _parked_scenario():
    """Shared arrange of the parked-worker tests: the events, the parked
    resolve body wired to them, and the submit-and-register task opener."""
    started = threading.Event()
    hold = threading.Event()
    worker_returned = threading.Event()

    def parked():
        return _parked_worker(started, hold, worker_returned)

    async def submitted(timeout_seconds):
        return asyncio.ensure_future(pt.bounded_thread_resolve(parked, timeout_seconds=timeout_seconds))

    return started, hold, worker_returned, submitted


def test_the_async_path_is_registered_too():
    """bounded_thread_resolve is the ASYNC DNS entry point -- its futures must register in the same
    saturation registry, or the chokepoint's guarantee holds for only one of two paths (adversarial pass
    5, confirmed defect).
    """
    started, hold, worker_returned, submitted = _parked_scenario()

    async def scenario():
        task = await submitted(5.0)
        await _await_registration(100)
        registered = pt.dns_in_flight_resolves()
        # A pre-start cancel skips the queued work item entirely, so cancel
        # only once the worker is provably inside parked() (hang-safe bound).
        await await_until(started.is_set, "the parked worker to start")
        task.cancel()
        hold.set()
        return registered

    registered = asyncio.run(scenario())
    assert registered >= 1, (
        f"the async resolve path bypassed the saturation registry (in-flight: {registered})"
    )
    _drain_parked_worker(worker_returned)


def _drain_parked_worker(worker_returned: threading.Event) -> None:
    """Shared tail of the parked-worker tests: the worker's own last act gates
    the drain; the poll closes only the return-to-callback window."""
    assert worker_returned.wait(10.0), "the parked worker never completed"
    _join_via_polling()
    assert pt.dns_in_flight_resolves() == 0, "a completed worker stayed registered"


def _parked_worker(started: threading.Event, hold: threading.Event, worker_returned: threading.Event) -> str:
    """A resolve body that signals started, parks on hold, signals returned."""
    started.set()
    hold.wait(timeout=10.0)
    worker_returned.set()
    return "parked"


async def _await_registration(poll_limit: int) -> None:
    """Yield the loop until the resolve registers, bounded and hang-safe."""
    for _ in range(poll_limit):
        if pt.dns_in_flight_resolves() >= 1:
            break
        await asyncio.sleep(0.01)


def _join_via_polling(seconds: float = 5.0) -> None:
    """Hang-guard join: poll the registry until drained, never a sleep loop."""
    deadline = time.monotonic() + seconds
    while pt.dns_in_flight_resolves() and time.monotonic() < deadline:
        time.sleep(0.01)


@pytest.mark.real_sleeps
def test_release_waits_for_the_registry_instead_of_racing_a_sibling_worker(monkeypatch):
    """release() joins only its own callers, so a registration held by any other
    thread is a sister survivor, not a leak: the door must wait for the shared
    registry to drain before it claims the zero (#2066).
    """
    parked = ParkedResolver(monkeypatch)
    parked.occupy(pt, 1)
    outcome: dict[str, object] = {}

    def releaser():
        try:
            # A decoy resolver: it owns no callers, so only the shared registry
            # can make the drain assertion fail.
            ParkedResolver(monkeypatch).release(pt)
            outcome["released"] = True
        except BaseException as exc:  # reported by the assertions below
            outcome["error"] = exc

    worker = threading.Thread(target=releaser, daemon=True)
    worker.start()
    try:
        worker.join(timeout=0.2)
        assert worker.is_alive(), (
            "release() asserted the shared registry was drained while a sibling "
            f"registration was still live (outcome={outcome})"
        )
    finally:
        # Runs on the red path too: the module's registry fixture asserts a drain.
        parked.release(pt)
    worker.join(timeout=10.0)
    assert not worker.is_alive(), "release() never returned after the registry drained"
    assert "error" not in outcome, f"release() raised: {outcome['error']!r}"


@pytest.mark.real_sleeps
def test_a_timed_out_wait_still_counts_the_worker(monkeypatch):
    """The registry must hold a future until the RESOLVER THREAD completes, not until the caller's wait times
    out: a getaddrinfo still running after the wait expires is exactly the blind window the saturation law
    exists to close. Released via Events, no wall-clock sleeps.
    """
    started, hold, worker_returned, submitted = _parked_scenario()

    async def scenario():
        task = await submitted(0.1)
        # The worker parks on ``hold``; ``started`` only proves it began, so the
        # loop stays free here while the registration becomes visible.
        await _await_registration(200)
        assert pt.dns_in_flight_resolves() >= 1, "the parked resolve never registered"
        occupied = ParkedResolver(monkeypatch)
        occupied.occupy(pt, pt.DNS_WORKERS - 1)
        # occupy() waits for >= DNS_WORKERS - 1 futures, but that count includes
        # the 1 pre-registered parked worker; wait for full saturation instead.
        deadline = time.monotonic() + 5.0
        while pt.dns_in_flight_resolves() < pt.DNS_WORKERS and time.monotonic() < deadline:
            time.sleep(0.01)
        assert pt.dns_in_flight_resolves() >= pt.DNS_WORKERS, (
            "resolver not fully saturated before the refusal probe"
        )
        try:
            with pytest.raises(pt.ResolverBudgetExceeded, match="budget"):
                await task  # the caller's wait expires; the WORKER is still parked
            assert started.is_set(), (
                "pickup lost the race with the 0.1s budget: the parked-worker premise is unestablished"
            )
            with pytest.raises(pt.ResolverBudgetExceeded, match="saturated"):
                # Wait expired, thread parked: with the parked worker counted the
                # pool is full and a fresh resolve must refuse fast.
                pt.bounded_addrinfo("victim.test")
            hold.set()
        finally:
            occupied.release(pt)

    asyncio.run(scenario())
    _drain_parked_worker(worker_returned)
