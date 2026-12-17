"""Per-test leak attribution for the store ledger (#1110).

A test whose own module leaves a connection open is named at its teardown; the
session sweep keeps the app-lifetime and support-machinery connections.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from collections.abc import Set as AbstractSet

import pytest

from tests._store_leak_ledger import (
    _LEDGER_LOCK,
    _NO_OWNER,
    _OWNERS,
    _SESSION_LEDGER,
    _SITES,
    TeardownVerdict,
    ledger_identity,
    live_sites_among,
    prune_closed_connections,
    session_identities,
)

_BEFORE = pytest.StashKey[frozenset[tuple[int, int | None]]]()
_TESTS_RUN = pytest.StashKey[int]()
_MISSING = object()
_WORKER_RECORDS: dict[str, object] = {}
LEAK_RECORD_KEY = "leak_sweep"


def leak_record(verdict: TeardownVerdict | None, tests_run: int) -> dict[str, object]:
    """The machine-readable sweep record: one per process, aggregated by the master."""
    record: dict[str, object] = {
        "sweep_ran": verdict is not None,
        "tests_run": tests_run,
        "red": 0,
        "owned_open": [],
        "unclosed_after_finalize": [],
        "finalized": 0,
        "closed": 0,
    }
    if verdict is not None:
        record.update(
            red=len(verdict.red),
            owned_open=list(verdict.owned_open),
            unclosed_after_finalize=list(verdict.unclosed_after_finalize),
            finalized=verdict.finalized,
            closed=verdict.closed,
        )
    return record


def aggregate_worker_records(records: Mapping[str, object]) -> str | None:
    """One verdict per worker: a missing, malformed or red record fails the run."""
    missing = sorted(name for name, record in records.items() if record is None)
    malformed = sorted(
        name for name, record in records.items() if record is not None and not isinstance(record, dict)
    )
    red = sorted(name for name, record in records.items() if isinstance(record, dict) and record.get("red"))
    red_sites: list[str] = []
    for name in red:
        record = records[name]
        if isinstance(record, dict):
            red_sites.extend(
                str(site) for key in ("owned_open", "unclosed_after_finalize") for site in record.get(key, [])
            )
    unswept = sorted(
        name
        for name, record in records.items()
        if isinstance(record, dict) and not record.get("sweep_ran") and record.get("tests_run")
    )
    problems: list[str] = []
    if missing or malformed:
        problems.append(f"WORKER_NO_VERDICT: no readable leak record from {missing + malformed}")
    if red:
        problems.append(
            f"OWNED_OPEN/UNCLOSED_AFTER_FINALIZE: red leak buckets reported by {red}: {sorted(red_sites)}"
        )
    if unswept:
        problems.append(f"WORKER_NO_VERDICT: worker(s) ran tests but the sweep did not: {unswept}")
    return " | ".join(problems) if problems else None


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    """Collect each worker's record as it finishes (the master reads workeroutput)."""
    workerid = getattr(getattr(node, "gateway", None), "id", None)
    if workerid is None:
        return
    _WORKER_RECORDS[workerid] = getattr(node, "workeroutput", {}).get(LEAK_RECORD_KEY)


def _sweep_problem(verdict: TeardownVerdict | None, worker_records: Mapping[str, object]) -> str | None:
    """The run's leak verdict: this process's sweep joined with every worker's record."""
    problems: list[str] = []
    if verdict is not None and verdict.red:
        problems.append(verdict.message())
    aggregate = aggregate_worker_records(worker_records) if worker_records else None
    if aggregate is not None:
        problems.append(aggregate)
    return " | ".join(problems) if problems else None


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    """Sweep after every session fixture finalizer, publish, then fail on a problem.

    A raised verdict would abort the xdist hookwrapper that sends workeroutput.
    """
    config = session.config
    tests_run = config.stash.get(_TESTS_RUN, 0)
    verdict = None
    if tests_run:
        from tests._store_leak_ledger import open_at_teardown
        from tests.conftest import close_module_app_stores

        close_module_app_stores()
        verdict = open_at_teardown()
    record = leak_record(verdict, tests_run)
    workeroutput = getattr(config, "workeroutput", None)
    if workeroutput is not None:
        workeroutput[LEAK_RECORD_KEY] = record
    problem = _sweep_problem(verdict, _WORKER_RECORDS)
    if problem is None:
        return
    session.exitstatus = pytest.ExitCode.TESTS_FAILED
    reporter = config.pluginmanager.getplugin("terminalreporter")
    if reporter is not None:
        reporter.write_line(f"LEAK GATE FAILED: {problem}")
    else:
        print(f"LEAK GATE FAILED: {problem}")


def ledger_snapshot() -> dict[int, sqlite3.Connection]:
    """Strong refs by id: holding them is what makes an id-reuse mismatch impossible."""
    with _LEDGER_LOCK:
        return dict(_SESSION_LEDGER)


def assert_no_live_test_connections(
    before: AbstractSet[tuple[int, int | None]] | Mapping[int, object], nodeid: str, module_name: str
) -> None:
    """Fail naming ``nodeid`` when its module left a connection open; ``before`` is its identity set.

    A closed entry is quiet; a probe raising anything but ProgrammingError is a crash.
    """
    prior = set(before)
    with _LEDGER_LOCK:
        opened = {cid: conn for cid, conn in _SESSION_LEDGER.items() if ledger_identity(conn) not in prior}
        owners = {cid: _OWNERS.get(cid, _NO_OWNER) for cid in opened}
        sites = {cid: _SITES.get(cid) for cid in opened}
    own = {cid: conn for cid, conn in opened.items() if owners[cid].caller_module == module_name}
    alive = live_sites_among(own)
    assert not alive, (
        f"{len(alive)} sqlite3.Connection object(s) opened by {nodeid} were never "
        f"closed at: {[sites[cid] if sites[cid] else '?' for cid in sorted(alive)]}"
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item):
    item.stash[_BEFORE] = session_identities()
    config = item.config
    config.stash[_TESTS_RUN] = config.stash.get(_TESTS_RUN, 0) + 1
    return (yield)


def combined_teardown_failure(
    teardown_failure: BaseException | None, check_failure: BaseException | None
) -> BaseException | None:
    """The failure to raise, keeping both: one gate never masks the other."""
    if teardown_failure is not None and check_failure is not None:
        return BaseExceptionGroup("teardown and per-test leak check", [teardown_failure, check_failure])
    return teardown_failure if teardown_failure is not None else check_failure


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item):
    """Check after every teardown, keeping any failure the teardown already raised."""
    before = item.stash.get(_BEFORE, _MISSING)
    teardown_failure = check_failure = None
    try:
        result = yield
    except BaseException as exc:
        teardown_failure, result = exc, None
    try:
        if before is not _MISSING:
            try:
                assert_no_live_test_connections(before, item.nodeid, item.module.__name__)
            except AssertionError as exc:
                check_failure = exc
    finally:
        if before is not _MISSING:
            del item.stash[_BEFORE]
        prune_closed_connections()
    failure = combined_teardown_failure(teardown_failure, check_failure)
    if failure is not None:
        raise failure
    return result


__all__ = ["assert_no_live_test_connections", "combined_teardown_failure", "ledger_snapshot"]
