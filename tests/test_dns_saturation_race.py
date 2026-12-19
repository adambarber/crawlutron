"""Saturation admission races across the sync and async DNS doors.

A caller that owns a slot before submission keeps the cap honest even while
another caller is parked inside the executor submit.
"""

import asyncio
import concurrent.futures
import socket
import threading
from collections.abc import Callable
from functools import partial

import pytest

import crawlutron.transport.pinned_dns as pt
from crawlutron.runtime import process_state
from tests._clocks import HANG_GUARD_SECONDS
from tests._fetcher_factories import (
    dns_resolutions,
    isolated_process,
    join_or_kill,
    wait_resolutions_settled,
    wait_until,
)


def _probe_registry(what: str, timeout: float) -> None:
    """Wait for an empty registry on a daemon so a held lock cannot hang teardown."""
    finished = threading.Event()
    failures: list[BaseException] = []

    def probe() -> None:
        try:
            wait_until(lambda: pt.dns_in_flight_resolves() == 0, what, timeout=timeout)
        except BaseException as exc:
            failures.append(exc)
        finally:
            finished.set()

    worker = threading.Thread(target=probe, daemon=True)
    worker.start()
    assert finished.wait(HANG_GUARD_SECONDS), f"{what}: registry probe blocked on the lock"
    assert not failures, failures[0]


@pytest.fixture(autouse=True)
def _settled_dns_registry(monkeypatch):
    """No registered DNS future may cross a race-row boundary."""
    dns_resolutions(monkeypatch)
    wait_resolutions_settled("a prior test leaked DNS futures", timeout=15.0)
    _probe_registry("a prior test leaked DNS futures", 15.0)
    yield
    _probe_registry("this race row leaked DNS futures", 5.0)


def _public_answer(*_args, **_kwargs):
    """A deterministic public getaddrinfo answer for the race rows."""
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]


def _new_future() -> concurrent.futures.Future[object]:
    """A fresh pending future for the scripted submit doubles."""
    return concurrent.futures.Future()


def _gated_submit(monkeypatch, first_entered: threading.Event, release: threading.Event):
    """Park the first executor submit until released; count every attempt."""
    real_submit = concurrent.futures.ThreadPoolExecutor.submit
    calls: list[object] = []

    def gated(self, fn, /, *args, **kwargs):
        calls.append(fn)
        if len(calls) == 1:
            first_entered.set()
            assert release.wait(HANG_GUARD_SECONDS), "the test never released the gated submit"
        return real_submit(self, fn, *args, **kwargs)

    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", gated)
    return calls


def _call_door(door: str, label: str, async_work: Callable[[], str] | None = None):
    """Exercise one public DNS door for the race matrix."""
    if door == "sync":
        return pt.bounded_addrinfo(f"{label}.test")
    work = async_work if async_work is not None else (lambda: label)
    return asyncio.run(pt.bounded_thread_resolve(work, timeout_seconds=None))


def _spawn(work: Callable[[], object]):
    """Run work on a daemon thread; report its value or error when it finishes."""
    outcome: dict[str, object] = {}
    done = threading.Event()

    def runner() -> None:
        try:
            outcome["value"] = work()
        except BaseException as exc:
            outcome["error"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    return thread, outcome, done


def _release_and_join(hold: threading.Event, threads: list[threading.Thread]) -> None:
    """Release a parked resolver hold and join every spawned worker under the hang guard."""
    hold.set()
    for thread in threads:
        thread.join(HANG_GUARD_SECONDS)


def _fail_first_submit(monkeypatch):
    """Make the first executor submit raise once; later submits delegate."""
    real_submit = concurrent.futures.ThreadPoolExecutor.submit
    attempts = {"count": 0}

    def failing_once(self, fn, /, *args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("executor refused the work")
        return real_submit(self, fn, *args, **kwargs)

    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", failing_once)
    return attempts


@pytest.mark.parametrize("door", ["sync", "async"])
def test_a_caller_parked_in_submit_still_owns_its_slot(monkeypatch, door):
    """Both doors reserve before submit, so a racing caller refuses without waiting.

    Mutant killers: dropping the pending reservation lets the second caller submit;
    holding the lock across submit blocks the second caller past the guard.
    """
    monkeypatch.setattr(pt, "DNS_WORKERS", 1)
    monkeypatch.setattr(socket, "getaddrinfo", _public_answer)
    first_entered = threading.Event()
    release = threading.Event()
    submit_calls = _gated_submit(monkeypatch, first_entered, release)
    first_thread, first_outcome, _ = _spawn(lambda: _call_door(door, "first"))
    second_thread = None
    try:
        assert first_entered.wait(HANG_GUARD_SECONDS), "first resolve never entered submit"
        second_thread, second_outcome, second_done = _spawn(lambda: _call_door(door, "second"))
        assert second_done.wait(HANG_GUARD_SECONDS), "second caller blocked on a lock held across submit"
        assert isinstance(second_outcome.get("error"), pt.ResolverBudgetExceeded), second_outcome
        assert str(second_outcome["error"]) == ("DNS resolver saturated (1 workers busy); refusing to queue")
        assert len(submit_calls) == 1, f"the racing caller also submitted: {len(submit_calls)}"
    finally:
        release.set()
        first_thread.join(HANG_GUARD_SECONDS)
        if second_thread is not None:
            second_thread.join(HANG_GUARD_SECONDS)
    assert not first_thread.is_alive(), "the gated first resolve never finished"
    if second_thread is not None:
        assert not second_thread.is_alive(), "the racing second caller never finished"
    expected = ["93.184.216.34"] if door == "sync" else "first"
    assert first_outcome == {"value": expected}, first_outcome


def _parked_fill_doubles(monkeypatch, door: str):
    """Park every cap filler inside the resolver; return its hold and async work."""
    hold = threading.Event()

    def parked_getaddrinfo(hostname, *_args, **_kwargs):
        if hostname.startswith("fill"):
            assert hold.wait(HANG_GUARD_SECONDS), "cap filler never released"
        return _public_answer()

    def parked_work() -> str:
        assert hold.wait(HANG_GUARD_SECONDS), "cap filler never released"
        return "async-ok"

    async_work = None
    if door == "sync":
        monkeypatch.setattr(socket, "getaddrinfo", parked_getaddrinfo)
    else:
        async_work = parked_work
    return hold, async_work


@pytest.mark.parametrize("door", ["sync", "async"])
def test_failed_submit_rolls_back_exact_capacity_arithmetic(monkeypatch, door):
    """After a failed submit, exact cap fillers refuse the next resolve.

    Mutant killers: rollback -= 2 underflows pending so a full cap admits one more;
    rollback -= 0 keeps pending full so filling the cap is refused instead.
    """
    cap = 2
    monkeypatch.setattr(pt, "DNS_WORKERS", cap)
    monkeypatch.setattr(socket, "getaddrinfo", _public_answer)
    attempts = _fail_first_submit(monkeypatch)
    with pytest.raises(RuntimeError, match="executor refused the work"):
        _call_door(door, "failed")
    attempts["count"] = 10
    hold, async_work = _parked_fill_doubles(monkeypatch, door)
    fillers = [_spawn(partial(_call_door, door, f"fill{index}", async_work)) for index in range(cap)]
    threads = [thread for thread, _, _ in fillers]
    try:
        wait_until(
            lambda: pt.dns_in_flight_resolves() == cap or any(done.is_set() for _, _, done in fillers),
            "cap fillers never registered",
        )
        assert pt.dns_in_flight_resolves() == cap, [outcome for _, outcome, _ in fillers]
        with pytest.raises(pt.ResolverBudgetExceeded) as caught:
            _call_door(door, "victim")
        expected_message = f"DNS resolver saturated ({cap} workers busy); refusing to queue"
        assert str(caught.value) == expected_message
    finally:
        _release_and_join(hold, threads)
    assert all(not thread.is_alive() for thread in threads), "a cap filler never finished"
    expected = ["93.184.216.34"] if door == "sync" else "async-ok"
    assert all(outcome == {"value": expected} for _, outcome, _ in fillers), [o for _, o, _ in fillers]
    wait_until(
        lambda: not process_state.owner_has_state("crawlutron.transport.pinned_dns"),
        "completed fillers stayed registered",
    )
    assert _call_door(door, "again") == (["93.184.216.34"] if door == "sync" else "again")


def _inline_completion_probe() -> None:
    """Child entry: two resolves whose submit returns an already-completed future."""

    def completed_submit(self, fn, /, *args, **kwargs):
        future: concurrent.futures.Future[object] = concurrent.futures.Future()
        future.set_result(fn(*args, **kwargs))
        return future

    pt.DNS_WORKERS = 1
    patcher = pytest.MonkeyPatch()
    patcher.setattr(socket, "getaddrinfo", _public_answer)
    patcher.setattr(concurrent.futures.ThreadPoolExecutor, "submit", completed_submit)
    assert pt.bounded_addrinfo("instant.test") == ["93.184.216.34"]
    assert pt.bounded_addrinfo("second.test") == ["93.184.216.34"]
    assert pt.dns_in_flight_resolves() == 0


def test_an_already_completed_submit_releases_its_slot_inline():
    """A done future discards inline under the reentrant lock without a leaked slot.

    Mutant killers: RLock->Lock wedges the daemon probe child past its join guard
    and fails by name here; dropping the done callback leaves the slot saturated.
    """
    worker = isolated_process(_inline_completion_probe)
    worker.daemon = True
    worker.start()
    try:
        join_or_kill(worker, HANG_GUARD_SECONDS, "the inline-completion probe child")
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join()
    assert worker.exitcode == 0, f"inline completion probe failed with exit code {worker.exitcode}"


def test_wait_interrupt_discards_the_registered_future_and_restores_capacity(monkeypatch):
    """A BaseException out of wait discards the future and frees its slot.

    Mutant killer: dropping the cleanup discard leaves the live future counted so
    the next resolve refuses saturated.
    """
    monkeypatch.setattr(pt, "DNS_WORKERS", 1)
    hold = threading.Event()

    def parked_getaddrinfo(hostname, *_args, **_kwargs):
        if hostname == "interrupt.test":
            if not hold.wait(HANG_GUARD_SECONDS):
                raise AssertionError("interrupted worker never released")
        return _public_answer()

    monkeypatch.setattr(socket, "getaddrinfo", parked_getaddrinfo)
    real_wait = concurrent.futures.wait
    calls = {"count": 0}

    def exploding_wait(fs, timeout=None):
        calls["count"] += 1
        if calls["count"] == 1:
            raise KeyboardInterrupt("wait interrupted")
        return real_wait(fs, timeout=timeout)

    monkeypatch.setattr(concurrent.futures, "wait", exploding_wait)
    try:
        with pytest.raises(KeyboardInterrupt, match="wait interrupted"):
            pt.bounded_addrinfo("interrupt.test")
        assert pt.bounded_addrinfo("next.test") == ["93.184.216.34"]
    finally:
        hold.set()


def test_reset_clears_a_live_future_and_restores_capacity(monkeypatch):
    """process_state reset cancels/clears live resolves under the lock, freeing capacity.

    Mutant killer: dropping the registry clear leaves the parked future counted,
    so the post-reset resolve refuses saturated.
    """
    monkeypatch.setattr(pt, "DNS_WORKERS", 1)
    hold = threading.Event()
    entered = threading.Event()

    def parked_getaddrinfo(hostname, *_args, **_kwargs):
        if hostname == "live.test":
            entered.set()
            if not hold.wait(HANG_GUARD_SECONDS):
                raise AssertionError("live worker never released")
        return _public_answer()

    monkeypatch.setattr(socket, "getaddrinfo", parked_getaddrinfo)
    worker, outcome, done = _spawn(lambda: pt.bounded_addrinfo("live.test"))
    try:
        assert entered.wait(HANG_GUARD_SECONDS), "live resolve never entered resolver"
        wait_until(lambda: pt.dns_in_flight_resolves() == 1, "live resolve never registered")
        process_state.reset_all_process_state()
        assert pt.dns_in_flight_resolves() == 0
        assert not process_state.owner_has_state("crawlutron.transport.pinned_dns")
        assert pt.bounded_addrinfo("after.test") == ["93.184.216.34"]
    finally:
        hold.set()
        worker.join(HANG_GUARD_SECONDS)
    assert not worker.is_alive(), "live resolve never finished"
    assert done.is_set()
    assert outcome == {"value": ["93.184.216.34"]}, outcome


def test_reset_cancels_a_pending_future_so_wait_reports_cancelled(monkeypatch):
    """Reset cancels a queued future; without cancel the caller hits its budget.

    Mutant killer: dropping future.cancel() leaves the pending future waiting so
    the resolve raises ResolverBudgetExceeded instead of CancelledError.
    """
    monkeypatch.setattr(pt, "DNS_WORKERS", 1)
    monkeypatch.setattr(pt, "DNS_WAIT_SECONDS", 0.1)

    def pending_submit(self, fn, /, *args, **kwargs):
        return _new_future()

    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", pending_submit)
    wait_called = threading.Event()

    def cooperative_wait(fs, timeout=None):
        wait_called.set()
        future = next(iter(fs))
        finished = threading.Event()
        future.add_done_callback(lambda _completed: finished.set())
        if not finished.wait(timeout if timeout is not None else HANG_GUARD_SECONDS):
            return set(), set(fs)
        return {future}, set()

    monkeypatch.setattr(concurrent.futures, "wait", cooperative_wait)
    worker, outcome, done = _spawn(lambda: pt.bounded_addrinfo("pending.test"))
    try:
        assert wait_called.wait(HANG_GUARD_SECONDS), "resolver never reached wait"
        assert pt.dns_in_flight_resolves() == 1
        process_state.reset_all_process_state()
        assert done.wait(HANG_GUARD_SECONDS), "resolve did not finish after reset cancel"
    finally:
        process_state.reset_all_process_state()
        worker.join(HANG_GUARD_SECONDS)
    assert not worker.is_alive(), "pending resolve never finished"
    assert isinstance(outcome.get("error"), concurrent.futures.CancelledError), outcome
    assert pt.dns_in_flight_resolves() == 0


class _StressLedger:
    """Thread-safe attempt ledger for the barrier stress row."""

    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.entered = 0
        self.submits = 0
        self.refusals: list[str] = []
        self.unexpected: list[str] = []
        self.results: list[object] = []

    def note_entered(self) -> None:
        with self.condition:
            self.entered += 1
            self.condition.notify_all()

    def note_submit(self) -> None:
        with self.condition:
            self.submits += 1

    def record[T](self, bucket: list[T], value: T) -> None:
        with self.condition:
            bucket.append(value)
            self.condition.notify_all()

    def wait_settled(self, workers: int) -> bool:
        with self.condition:
            return self.condition.wait_for(
                lambda: self.entered + len(self.refusals) + len(self.unexpected) == workers,
                timeout=HANG_GUARD_SECONDS,
            )


def _park(ledger: _StressLedger, hold: threading.Event) -> None:
    ledger.note_entered()
    if not hold.wait(HANG_GUARD_SECONDS):
        raise AssertionError("stress hold was never released")


def _install_stress_executor(monkeypatch, ledger: _StressLedger, hold: threading.Event):
    """Make every admitted resolve park on the hold and count submissions."""

    def parked_getaddrinfo(*_args, **_kwargs):
        _park(ledger, hold)
        return _public_answer()

    def parked_work():
        _park(ledger, hold)
        return "async-ok"

    real_submit = concurrent.futures.ThreadPoolExecutor.submit

    def counting_submit(self, fn, /, *args, **kwargs):
        ledger.note_submit()
        return real_submit(self, fn, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", parked_getaddrinfo)
    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", counting_submit)
    return parked_work


def _run_stress_caller(
    index: int,
    ledger: _StressLedger,
    barrier: threading.Barrier,
    parked_work: Callable[[], str],
) -> None:
    barrier.wait()
    try:
        door = "sync" if index % 2 == 0 else "async"
        value = _call_door(door, f"stress-{index}", parked_work)
    except pt.ResolverBudgetExceeded as exc:
        ledger.record(ledger.refusals, str(exc))
    except BaseException as exc:
        ledger.record(ledger.unexpected, repr(exc))
    else:
        ledger.record(ledger.results, value)


def test_barrier_stress_admits_at_most_the_cap_across_both_doors(monkeypatch):
    """Eight racing threads against cap two admit exactly two and register both.

    Mutant killer: changing >= to > admits a third; dropping registration leaves
    the two live workers uncounted.
    """
    cap, workers = 2, 8
    monkeypatch.setattr(pt, "DNS_WORKERS", cap)
    hold = threading.Event()
    barrier = threading.Barrier(workers)
    ledger = _StressLedger()
    parked_work = _install_stress_executor(monkeypatch, ledger, hold)
    threads = [
        threading.Thread(
            target=_run_stress_caller,
            args=(i, ledger, barrier, parked_work),
            daemon=True,
        )
        for i in range(workers)
    ]
    for thread in threads:
        thread.start()
    try:
        assert ledger.wait_settled(workers), (
            f"stress callers never settled: entered={ledger.entered} refusals={ledger.refusals}"
        )
        assert ledger.entered == cap, f"admitted {ledger.entered} resolvers past cap {cap}"
        assert ledger.submits == cap, f"submit ran {ledger.submits} times for cap {cap}"
        assert ledger.unexpected == [], ledger.unexpected
        expected_refusal = f"DNS resolver saturated ({cap} workers busy); refusing to queue"
        assert ledger.refusals == [expected_refusal] * (workers - cap)
        wait_until(lambda: pt.dns_in_flight_resolves() == cap, "admitted resolves never registered")
    finally:
        _release_and_join(hold, threads)
    assert all(not thread.is_alive() for thread in threads), "a stress caller never finished"
    assert len(ledger.results) == cap, ledger.results
    assert ledger.unexpected == [], ledger.unexpected
    assert pt.dns_in_flight_resolves() == 0, "stress resolves stayed registered"
