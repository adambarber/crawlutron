"""Store-leak verdict units (#1110): owner buckets, worker records, the aggregate.

The session sweep's input is a ledger of every connection a test opened; these
units pin one verdict per connection, a worker's record, and the master's read.
"""

from __future__ import annotations

import sqlite3
import threading
import weakref

from tests._store_leak_hooks import LEAK_RECORD_KEY, aggregate_worker_records, leak_record
from tests._store_leak_ledger import (
    _NO_OWNER,
    _REAL_CONNECT,
    TeardownVerdict,
    open_at_teardown,
    still_executing,
)
from tests._store_leak_session import _forget_connection, _isolated_session_ledger, _seed_ledger


class _OwnerStandIn:
    """A weakref-able stand-in: the buckets read identity, never a store API."""


def _live_owner() -> tuple[object, weakref.ref[object]]:
    """An owner object held alive by the caller, plus its weakref."""
    owner = _OwnerStandIn()
    ref: weakref.ref[object] = weakref.ref(owner)
    return owner, ref


def _dead_owner() -> weakref.ref[object]:
    """A weakref whose referent is already gone: the finalizer's owner died."""
    owner = _OwnerStandIn()
    ref: weakref.ref[object] = weakref.ref(owner)
    del owner
    return ref


def test_a_live_owning_store_left_open_is_owned_open_not_pending(tmp_path, monkeypatch) -> None:
    """M1: without the ownership capture a held store degrades to the pending bucket."""
    import sqlite3

    from tests._policy_factories import job_store
    from tests._store_leak_ledger import _tracking_connect

    monkeypatch.setattr(sqlite3, "connect", _tracking_connect)
    with _isolated_session_ledger():
        store = job_store(tmp_path / "owned.db")
        try:
            verdict = open_at_teardown()
        finally:
            store.close()
        assert len(verdict.owned_open) == 1, verdict
        assert "JobStore" in verdict.owned_open[0], verdict
        assert verdict.unclosed_after_finalize == (), verdict


def test_a_dropped_store_in_a_cycle_is_finalized_by_the_one_collect(tmp_path) -> None:
    """QUIET: the pending owner gets one collect, and a working finalizer counts finalized."""
    from tests._policy_factories import job_store

    store = job_store(tmp_path / "cyclic.db")
    conn = store._conn
    cycle: list[object] = [store]
    cycle.append(cycle)
    ref = weakref.ref(store)
    del store, cycle
    with _isolated_session_ledger():
        _seed_ledger(conn, _NO_OWNER, store_ref=ref)
        verdict = open_at_teardown()
    assert verdict.finalized == 1, verdict
    assert verdict.red == (), verdict


def test_a_detached_finalizer_without_close_reds_unclosed_after_finalize() -> None:
    """M4: an owner that detached its finalizer without closing stays open after collect."""
    conn = _REAL_CONNECT(":memory:")
    try:
        with _isolated_session_ledger():
            _seed_ledger(conn, _NO_OWNER, store_ref=_dead_owner())
            verdict = open_at_teardown()
        assert len(verdict.unclosed_after_finalize) == 1, verdict
        assert verdict.owned_open == (), verdict
    finally:
        conn.close()


def test_a_closed_connection_is_quiet() -> None:
    conn = _REAL_CONNECT(":memory:")
    conn.close()
    with _isolated_session_ledger():
        _seed_ledger(conn, _NO_OWNER)
        verdict = open_at_teardown()
    assert verdict.red == (), verdict
    assert verdict.closed == 1, verdict


def test_the_buckets_partition_zero_one_and_many_connections() -> None:
    """Boundary: nothing tracked is quiet, and every id lands in exactly one bucket."""
    with _isolated_session_ledger():
        assert open_at_teardown() == TeardownVerdict((), (), 0, 0)
        owner, owner_ref = _live_owner()
        closed = _REAL_CONNECT(":memory:")
        closed.close()
        owned = _REAL_CONNECT(":memory:")
        detached = _REAL_CONNECT(":memory:")
        try:
            _seed_ledger(closed, _NO_OWNER)
            _seed_ledger(owned, _NO_OWNER, store_ref=owner_ref)
            _seed_ledger(detached, _NO_OWNER, store_ref=_dead_owner())
            verdict = open_at_teardown()
        finally:
            owned.close()
            detached.close()
        assert owner_ref() is owner
        assert (
            len(verdict.owned_open),
            len(verdict.unclosed_after_finalize),
            verdict.closed,
        ) == (1, 1, 1), verdict


def test_the_record_of_a_ran_sweep_carries_its_buckets() -> None:
    verdict = TeardownVerdict(("owned site",), ("unclosed site",), finalized=2, closed=3)
    record = leak_record(verdict, tests_run=7)
    assert record["sweep_ran"] is True
    assert record["tests_run"] == 7
    assert record["red"] == 2
    assert record["owned_open"] == ["owned site"]
    assert record["unclosed_after_finalize"] == ["unclosed site"]
    assert record["finalized"] == 2
    assert record["closed"] == 3


def test_the_record_of_a_skipped_sweep_is_not_a_green_verdict() -> None:
    record = leak_record(None, tests_run=0)
    assert record["sweep_ran"] is False
    assert record["red"] == 0
    assert record["tests_run"] == 0


def test_the_aggregate_is_quiet_when_every_worker_reported_zero() -> None:
    records = {"gw0": leak_record(TeardownVerdict((), (), 1, 2), tests_run=4), "gw1": leak_record(None, 0)}
    assert aggregate_worker_records(records) is None


def test_the_aggregate_reds_a_worker_with_no_record_naming_it() -> None:
    problem = aggregate_worker_records({"gw0": leak_record(TeardownVerdict((), (), 1, 2), 4), "gw1": None})
    assert problem is not None
    assert "WORKER_NO_VERDICT" in problem
    assert "gw1" in problem
    assert "gw0" not in problem


def test_the_aggregate_distinguishes_a_red_bucket_from_a_malformed_record() -> None:
    red = aggregate_worker_records({"gw0": leak_record(TeardownVerdict(("site",), (), 0, 0), 1)})
    malformed = aggregate_worker_records({"gw0": "not-a-record"})
    assert red is not None
    assert "gw0" in red
    assert "WORKER_NO_VERDICT" not in red
    assert malformed is not None
    assert "WORKER_NO_VERDICT" in malformed
    assert red != malformed


def test_the_aggregate_is_quiet_for_a_zero_test_worker_that_never_swept() -> None:
    """A worker that executed nothing has nothing to sweep: no verdict required."""
    assert aggregate_worker_records({"gw7": leak_record(None, tests_run=0)}) is None


def test_the_aggregate_reds_a_worker_that_ran_tests_without_a_sweep() -> None:
    problem = aggregate_worker_records({"gw3": leak_record(None, tests_run=5)})
    assert problem is not None
    assert "gw3" in problem
    assert "sweep" in problem


def test_the_record_key_is_the_aggregated_one() -> None:
    """One spelling: the worker's published key and the master's read are the same."""
    assert LEAK_RECORD_KEY == "leak_sweep"


def test_an_explicit_job_store_close_detaches_its_gc_finalizer(tmp_path) -> None:
    """The close door leaves no armed finalizer holding the closed connection."""
    from tests._policy_factories import job_store

    store = job_store(tmp_path / "detached.db")
    conn = store._conn
    armed = store._lifecycle
    assert armed is not None
    store.close()
    assert store._lifecycle is None
    assert armed.alive is False
    assert still_executing(conn) is False


def test_a_cross_thread_probe_of_an_open_connection_is_live() -> None:
    """A probe from another thread must not read as closed: an open leak stays visible."""
    conn = _REAL_CONNECT(":memory:")
    verdict: list[bool] = []
    try:
        prober = threading.Thread(target=lambda: verdict.append(still_executing(conn)))
        prober.start()
        prober.join()
        assert verdict == [True]
    finally:
        conn.close()


def test_a_connection_opened_in_another_thread_is_live_from_this_one(monkeypatch) -> None:
    """An off-thread connection reads live while open, and its own close is recorded."""
    from tests._store_leak_ledger import _tracking_connect

    monkeypatch.setattr(sqlite3, "connect", _tracking_connect)
    opened: list[sqlite3.Connection] = []
    ready, release = threading.Event(), threading.Event()

    def opener() -> None:
        opened.append(sqlite3.connect(":memory:"))
        ready.set()
        release.wait(timeout=10)
        opened[0].close()

    thread = threading.Thread(target=opener)
    thread.start()
    try:
        assert ready.wait(timeout=10)
        assert still_executing(opened[0]) is True
        release.set()
        thread.join()
        assert still_executing(opened[0]) is False
    finally:
        release.set()
        thread.join()
        _forget_connection(opened[0])


def test_a_closed_connection_probed_from_another_thread_stays_quiet() -> None:
    """A thread-agnostic connection is PROVABLY closed from any thread: never a red.

    Mutant killer: a classifier that treats every cross-thread probe as live reds
    this row (and two legitimate peer connections in the battery).
    """
    conn = _REAL_CONNECT(":memory:", check_same_thread=False)
    conn.close()
    verdict: list[bool] = []
    prober = threading.Thread(target=lambda: verdict.append(still_executing(conn)))
    prober.start()
    prober.join()
    assert verdict == [False]


def test_the_sweep_problem_joins_this_process_and_every_worker() -> None:
    """One verdict: the local sweep and the workers' records never mask each other."""
    from tests._store_leak_hooks import _sweep_problem

    assert _sweep_problem(None, {}) is None
    assert _sweep_problem(TeardownVerdict((), (), 1, 2), {}) is None
    local = _sweep_problem(TeardownVerdict(("site",), (), 0, 0), {})
    assert local is not None and "site" in local
    worker = _sweep_problem(None, {"gw0": None})
    assert worker is not None and "WORKER_NO_VERDICT" in worker
    both = _sweep_problem(TeardownVerdict(("site",), (), 0, 0), {"gw1": leak_record(None, tests_run=3)})
    assert both is not None and "site" in both and "gw1" in both
