"""Per-test leak attribution for the store ledger (#1110).

A test whose own module leaves a connection open is named at its teardown; the
session sweep keeps the app-lifetime and support-machinery connections.
"""

from __future__ import annotations

import sqlite3

import pytest

from tests._store_leak_ledger import (
    _LEDGER_LOCK,
    _NO_OWNER,
    _OWNERS,
    _SESSION_LEDGER,
    _SITES,
    live_sites_among,
)

_BEFORE = pytest.StashKey[dict[int, sqlite3.Connection]]()


def ledger_snapshot() -> dict[int, sqlite3.Connection]:
    """Strong refs by id: holding them is what makes an id-reuse mismatch impossible."""
    with _LEDGER_LOCK:
        return dict(_SESSION_LEDGER)


def assert_no_live_test_connections(
    before: dict[int, sqlite3.Connection], nodeid: str, module_name: str
) -> None:
    """Fail naming ``nodeid`` when its own module's code left a connection open.

    A closed or absent entry is quiet, and a probe raising anything but
    ProgrammingError is a crash surfaced as itself, never folded into a leak.
    """
    with _LEDGER_LOCK:
        opened = {cid: conn for cid, conn in _SESSION_LEDGER.items() if before.get(cid) is not conn}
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
    item.stash[_BEFORE] = ledger_snapshot()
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
    before = item.stash.get(_BEFORE, None)
    teardown_failure = check_failure = None
    try:
        result = yield
    except BaseException as exc:
        teardown_failure, result = exc, None
    if before is not None:
        try:
            assert_no_live_test_connections(before, item.nodeid, item.module.__name__)
        except AssertionError as exc:
            check_failure = exc
    failure = combined_teardown_failure(teardown_failure, check_failure)
    if failure is not None:
        raise failure
    return result


__all__ = ["assert_no_live_test_connections", "combined_teardown_failure", "ledger_snapshot"]
