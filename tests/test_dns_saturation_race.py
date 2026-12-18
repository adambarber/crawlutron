"""Saturation admission races across the sync and async DNS doors.

A caller that owns a slot before submission keeps the cap honest even while
another caller is parked inside the executor submit.
"""

import asyncio
import concurrent.futures
import socket
import threading
from collections.abc import Callable

import pytest

import crawlutron.transport.pinned_dns as pt
from tests._clocks import HANG_GUARD_SECONDS
from tests._fetcher_factories import dns_resolutions, wait_resolutions_settled, wait_until


@pytest.fixture(autouse=True)
def _settled_dns_registry(monkeypatch):
    """No registered DNS future may cross a race-row boundary."""
    dns_resolutions(monkeypatch)
    wait_resolutions_settled("a prior test leaked DNS futures", timeout=15.0)
    wait_until(
        lambda: pt.dns_in_flight_resolves() == 0,
        "a prior test leaked DNS futures",
        timeout=15.0,
    )
    yield
    wait_until(
        lambda: pt.dns_in_flight_resolves() == 0,
        "this race row leaked DNS futures",
    )


def _public_answer(*_args, **_kwargs):
    """A deterministic public getaddrinfo answer for the race rows."""
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]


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


@pytest.mark.parametrize("door", ["sync", "async"])
def test_a_caller_parked_in_submit_still_owns_its_slot(monkeypatch, door):
    """Both doors reserve before submit, so a racing caller refuses exactly.

    Mutant killer: dropping the pending reservation lets the second caller reach
    submit (submit_count == 2); the async arm kills a door that skips reservation.
    """
    monkeypatch.setattr(pt, "DNS_WORKERS", 1)
    monkeypatch.setattr(socket, "getaddrinfo", _public_answer)
    first_entered = threading.Event()
    release = threading.Event()
    submit_calls = _gated_submit(monkeypatch, first_entered, release)
    outcome: dict[str, object] = {}

    def first() -> None:
        try:
            outcome["value"] = _call_door(door, "first")
        except BaseException as exc:
            outcome["error"] = exc

    first_thread = threading.Thread(target=first, daemon=True)
    first_thread.start()
    try:
        assert first_entered.wait(HANG_GUARD_SECONDS), "first resolve never entered submit"
        with pytest.raises(pt.ResolverBudgetExceeded) as caught:
            _call_door(door, "second")
        assert str(caught.value) == "DNS resolver saturated (1 workers busy); refusing to queue"
        assert len(submit_calls) == 1, f"the racing caller also submitted: {len(submit_calls)}"
    finally:
        release.set()
        first_thread.join(HANG_GUARD_SECONDS)
    assert not first_thread.is_alive(), "the gated first resolve never finished"
    expected = ["93.184.216.34"] if door == "sync" else "first"
    assert outcome == {"value": expected}, outcome


def test_submit_failure_and_completion_release_the_reserved_slot(monkeypatch):
    """A failed submit rolls back its reservation; a completed future is discarded.

    Mutant killer: dropping rollback leaves cap=1 saturated after the raise;
    dropping the done-callback discard saturates the next sequential resolve.
    """
    monkeypatch.setattr(pt, "DNS_WORKERS", 1)
    monkeypatch.setattr(socket, "getaddrinfo", _public_answer)
    real_submit = concurrent.futures.ThreadPoolExecutor.submit
    attempts = {"count": 0}

    def failing_once(self, fn, /, *args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("executor refused the work")
        return real_submit(self, fn, *args, **kwargs)

    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", failing_once)
    with pytest.raises(RuntimeError, match="executor refused the work"):
        pt.bounded_addrinfo("first.test")
    assert pt.bounded_addrinfo("second.test") == ["93.184.216.34"]
    assert pt.bounded_addrinfo("third.test") == ["93.184.216.34"]
    attempts["count"] = 0
    with pytest.raises(RuntimeError, match="executor refused the work"):
        asyncio.run(pt.bounded_thread_resolve(lambda: "first", timeout_seconds=None))
    assert asyncio.run(pt.bounded_thread_resolve(lambda: "second", timeout_seconds=None)) == "second"
    assert asyncio.run(pt.bounded_thread_resolve(lambda: "third", timeout_seconds=None)) == "third"


def test_an_already_completed_submit_releases_its_slot_inline(monkeypatch):
    """A done future discards inline under the reentrant lock without leaking a slot.

    Mutant killer: dropping the done callback leaves the completed future counted,
    so the next sequential resolve refuses at cap=1.
    """
    monkeypatch.setattr(pt, "DNS_WORKERS", 1)
    monkeypatch.setattr(socket, "getaddrinfo", _public_answer)

    def completed_submit(self, fn, /, *args, **kwargs):
        future: concurrent.futures.Future[object] = concurrent.futures.Future()
        future.set_result(_public_answer())
        return future

    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", completed_submit)
    assert pt.bounded_addrinfo("instant.test") == ["93.184.216.34"]
    assert pt.bounded_addrinfo("second.test") == ["93.184.216.34"]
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
        hold.set()
        for thread in threads:
            thread.join(HANG_GUARD_SECONDS)
    assert all(not thread.is_alive() for thread in threads), "a stress caller never finished"
    assert len(ledger.results) == cap, ledger.results
    assert ledger.unexpected == [], ledger.unexpected
    assert pt.dns_in_flight_resolves() == 0, "stress resolves stayed registered"
