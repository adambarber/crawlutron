"""Nested-session proofs for the store-leak gates (#1110).

Each test runs a real pytest session against a planted module, so the gates
are shown wired end to end; the ledger units live beside their door.
"""

from __future__ import annotations

import os
import re

from tests._store_leak_session import (
    LEAK_VERDICT,
    planted_app_owned_leftover,
    planted_dropped_record,
    planted_early_exit_module,
    planted_fixture_leak_module,
    planted_held_store_module,
    planted_leak_module,
    planted_session_fixture,
    planted_sweepless_session,
    run_nested_session,
    write_ini,
)


def test_a_fixture_that_leaks_reds_the_per_test_check_naming_it(tmp_path):
    """Setup-order pin: a fixture's open must be inside the snapshot's window.

    A snapshot taken after setup misses it, so the per-test gate stays quiet and only the
    session sweep names the leak."""
    module = planted_fixture_leak_module(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path))
    assert code == 1, output
    assert re.search(r"opened by \S+::test_fixture_leak were never closed", output), output


def test_a_leak_reds_the_session_sweep_fixture_at_teardown(tmp_path):
    """The pin the fixture lacked: a planted leak reds at TEARDOWN, naming the nodeid.

    Kills the mutant that deletes the sweep from ``pytest_sessionfinish``: no verdict, no error.
    """
    module = planted_leak_module(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path))
    assert code == 1, output
    assert LEAK_VERDICT in output, output
    assert "test_planted_leak.py::test_planted_leak" in output, output


def test_a_leak_reds_the_per_test_check_naming_its_own_test(tmp_path):
    """Walk-past: the per-test gate names the leaking test, before the session sweep.

    Kills the mutant that deletes the per-test check: the plant then passes its own
    test and reds only at session teardown (``test_a_leak_reds_the_session_sweep...``).
    """
    module = planted_leak_module(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path))
    assert code == 1, output
    assert re.search(r"opened by \S+::test_planted_leak were never closed", output), output
    assert LEAK_VERDICT in output, output


def test_a_sibling_workers_leak_is_attributed_to_its_own_nodeid(tmp_path):
    """Under xdist the clean module stays green; the master names the leak's site."""
    (tmp_path / "test_leaky_module.py").write_text(
        "import sqlite3\n\n\ndef test_leaky():\n    conn = sqlite3.connect(':memory:')\n    assert conn\n",
        encoding="utf-8",
    )
    (tmp_path / "test_clean_module.py").write_text(
        "import sqlite3\n\n\ndef test_clean():\n    sqlite3.connect(':memory:').close()\n",
        encoding="utf-8",
    )
    code, output = run_nested_session(tmp_path, write_ini(tmp_path), "-n", "2")
    assert code == 1, output
    assert "red leak buckets reported by" in output, output
    assert "test_leaky_module.py::test_leaky" in output, output
    assert "ERROR at teardown" not in output, output


def test_the_sweep_is_quiet_when_the_planted_connection_is_closed_first(tmp_path):
    """Distinguishes leak-present from fixture-not-executed: a closed connection stays green."""
    module = tmp_path / "test_planted_leak.py"
    module.write_text(
        "import sqlite3\n\n\ndef test_planted_leak():\n"
        "    conn = sqlite3.connect(':memory:')\n    conn.close()\n    assert conn\n",
        encoding="utf-8",
    )
    code, output = run_nested_session(module, write_ini(tmp_path))
    assert code == 0, output
    assert LEAK_VERDICT not in output, output


def test_the_sweep_runs_and_recovers_the_app_factorys_leftover(tmp_path):
    """Only a running sweep recovers the leftover: sessionfinish reads the ledger after it.

    The old shape passed under the mutant that deletes the sweep fixture, because a
    run that never asserts exits 0. The marker is a value only the close produces.
    """
    module = planted_app_owned_leftover(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path))
    assert code == 0, output
    assert "LEFTOVER-STILL-TRACKED=False" in output, output


def test_a_clean_worker_verdict_keeps_the_master_quiet(tmp_path):
    """QUIET: every worker reports zero red, so the master's aggregate passes.

    Kills M2 (the workeroutput write deleted): with no record the master reds.
    """
    module = tmp_path / "test_clean.py"
    module.write_text("def test_clean():\n    assert True\n", encoding="utf-8")
    code, output = run_nested_session(module, write_ini(tmp_path), "-n", "2")
    assert code == 0, output
    assert "WORKER_NO_VERDICT" not in output, output


def test_a_held_store_leak_reds_serial_and_parallel_naming_the_owner(tmp_path):
    """RED: a store held open by a live owner is OWNED_OPEN in serial and under -n 2."""
    module = planted_held_store_module(tmp_path)
    for extra in (("-n", "0"), ("-n", "2")):
        code, output = run_nested_session(module, write_ini(tmp_path), *extra)
        assert code == 1, (extra, output)
        assert "OWNED_OPEN" in output, (extra, output)


def test_a_worker_that_ran_tests_without_a_sweep_reds_the_master_aggregate(tmp_path):
    """The master reads records: a worker with tests but no sweep is WORKER_NO_VERDICT."""
    module = tmp_path / "test_clean.py"
    module.write_text("def test_clean():\n    assert True\n", encoding="utf-8")
    planted_sweepless_session(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path), "-n", "2")
    assert code == 1, output
    assert "WORKER_NO_VERDICT" in output, output


def test_an_early_exit_still_reports_its_red_verdict(tmp_path):
    """A session that exits mid-run still publishes its red record.

    Kills the mutant that asserts the sweep verdict in the fixture: its raise
    aborts the publish hook, so the master reads no verdict where the truth is red.
    """
    module = planted_early_exit_module(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path), "-n", "2")
    assert code == 1, output
    assert "WORKER_NO_VERDICT" not in output, output
    assert "OWNED_OPEN/UNCLOSED_AFTER_FINALIZE" in output, output


def test_a_dropped_worker_record_reds_the_master_as_no_verdict(tmp_path):
    """The missing-record branch is wired end to end, not only unit-callable."""
    module = tmp_path / "test_clean.py"
    module.write_text("def test_clean():\n    assert True\n", encoding="utf-8")
    planted_dropped_record(tmp_path)
    code, output = run_nested_session(module, write_ini(tmp_path), "-n", "2")
    assert code == 1, output
    assert "WORKER_NO_VERDICT" in output, output


def test_a_session_fixture_torn_down_after_the_sweep_is_not_a_leak(tmp_path):
    """The sweep reads the ledger after every session fixture finalizer.

    Kills the definition-ordered fixture shape: it tore down before a holding fixture.
    """
    module = tmp_path / "test_clean.py"
    module.write_text("def test_clean():\n    assert True\n", encoding="utf-8")
    plugin_dir = planted_session_fixture(tmp_path)
    pythonpath = f"{plugin_dir}{os.pathsep}{os.environ.get('PYTHONPATH', '')}"
    code, output = run_nested_session(
        module,
        write_ini(tmp_path),
        env={"PYTHONPATH": pythonpath},
        plugins=("held_connection_plugin",),
    )
    assert code == 0, output
    assert LEAK_VERDICT not in output, output


import json
import pathlib

import pytest

from tests._store_leak_hooks import assert_no_live_test_connections
from tests._store_leak_ledger import (
    _NO_OWNER,
    _REAL_CONNECT,
    _SESSION_LEDGER,
    _RecordedConnection,
    ledger_identity,
    session_identities,
)
from tests._store_leak_session import _isolated_session_ledger, _seed_ledger
from tests._walk_primitives import read_file_text


def test_pruning_closed_connections_leaves_only_live_entries() -> None:
    """The prune door forgets closed rows and keeps open ones in every session table."""
    import tests._store_leak_ledger as ledger

    prune = getattr(ledger, "prune_closed_connections", None)
    assert prune is not None, "the ledger declares no prune_closed_connections door"
    closed = _REAL_CONNECT(":memory:", factory=_RecordedConnection)
    live = _REAL_CONNECT(":memory:")
    closed.close()
    try:
        with _isolated_session_ledger():
            _seed_ledger(closed, _NO_OWNER)
            _seed_ledger(live, _NO_OWNER)
            removed = prune()
            assert removed == 1, f"prune removed {removed}, expected the one closed row"
            assert id(closed) not in _SESSION_LEDGER
            assert id(live) in _SESSION_LEDGER
    finally:
        live.close()
        ledger._forget_connection(live)


def test_reused_id_with_a_new_generation_still_reds_a_live_leak() -> None:
    """Identity + generation, not a bare id: an id collision cannot hide a new leak."""
    from tests._store_leak_ledger import _Owner

    conn = _REAL_CONNECT(":memory:", factory=_RecordedConnection)
    conn.ledger_generation = 1
    try:
        with _isolated_session_ledger():
            _seed_ledger(conn, _Owner("tests.fake", "test"))
            before = session_identities()
            assert ledger_identity(conn) in before
            conn.ledger_generation = 2
            with pytest.raises(AssertionError, match="never closed"):
                assert_no_live_test_connections(before, "tests/fake.py::t", "tests.fake")
    finally:
        conn.close()


_RETENTION_PLUGIN = """\
import json
import os
import pytest

from tests._store_leak_hooks import _BEFORE
from tests._store_leak_ledger import _SESSION_LEDGER

_LAST = {}
_ROWS = []


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    _LAST["item"] = item


def pytest_runtest_call(item):
    value = item.stash.get(_BEFORE, None)
    _LAST["before_type"] = type(value).__name__
    _LAST["before_is_mapping"] = isinstance(value, dict)


def pytest_runtest_logfinish(nodeid, location):
    item = _LAST.get("item")
    present = item is not None and _BEFORE in item.stash
    _ROWS.append(
        {
            "nodeid": nodeid,
            "stash_present": present,
            "before_type": _LAST.get("before_type"),
            "before_is_mapping": _LAST.get("before_is_mapping"),
            "ledger_len": len(_SESSION_LEDGER),
        }
    )
    with open(os.environ["RETAIN_REPORT_PATH"], "w", encoding="utf-8") as handle:
        json.dump(_ROWS, handle)
"""

_RETENTION_MODULE = """\
import sqlite3


def test_first_store_closes():
    conn = sqlite3.connect(":memory:")
    assert conn is not None
    conn.close()


def test_second_store_closes():
    conn = sqlite3.connect(":memory:")
    assert conn is not None
    conn.close()
"""


def test_back_to_back_store_tests_leave_no_ledger_or_stash_retention(tmp_path: pathlib.Path) -> None:
    """Two store-opening tests leave the session ledger flat and no stash snapshot behind."""
    package = tmp_path / "tests"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    module = package / "test_stores.py"
    module.write_text(_RETENTION_MODULE, encoding="utf-8")
    (tmp_path / "conftest.py").write_text(
        "import pathlib\nimport sys\n"
        "_HERE = pathlib.Path(__file__).parent\n"
        "sys.path.insert(0, str(_HERE))\n"
        "import tests\n"
        'tests.__path__.append(str(_HERE / "tests"))\n',
        encoding="utf-8",
    )
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "retention_probe.py").write_text(_RETENTION_PLUGIN, encoding="utf-8")
    report = tmp_path / "retention.json"
    pythonpath = f"{plugin_dir}{os.pathsep}{os.environ.get('PYTHONPATH', '')}"
    code, output = run_nested_session(
        module,
        write_ini(tmp_path),
        env={"PYTHONPATH": pythonpath, "RETAIN_REPORT_PATH": str(report)},
        plugins=("retention_probe",),
    )
    assert code == 0, output
    rows = json.loads(read_file_text(report))
    assert len(rows) == 2, rows
    assert {row["nodeid"] for row in rows} == {
        "tests/test_stores.py::test_first_store_closes",
        "tests/test_stores.py::test_second_store_closes",
    }
    for row in rows:
        assert row["stash_present"] is False, f"the per-test stash snapshot survived teardown: {row}"
        assert row["before_is_mapping"] is False, f"the hook stored a full ledger snapshot dict: {row}"
    assert rows[0]["ledger_len"] == rows[1]["ledger_len"], (
        f"closed connections stayed in the session ledger: {rows}"
    )


def test_robots_process_caches_are_cleared_by_reset() -> None:
    """Populated robots rules, pattern, and inflight caches are owned by the process reset."""
    from crawlutron.runtime import process_state
    from crawlutron.transport import robots
    from tests._policy_factories import UNRESTRICTED_HOST_POLICY

    pattern_cache = vars(robots)["_robots_pattern_cache"]
    inflight = vars(robots)["_inflight"]
    reset_owner = vars(robots)["_reset"]
    rules_key = ("https://cache-reset.example", UNRESTRICTED_HOST_POLICY)
    rules_value = robots.RobotsRules(
        rules=[], sitemaps=[], crawl_delay=None, source=robots.RobotsSource.policy
    )
    robots.robots_cache.put(rules_key, rules_value)
    assert len(robots.robots_cache) == 1
    reset_owner()
    assert len(robots.robots_cache) == 0, "the robots owner reset left the 2048-entry rules cache populated"
    robots.robots_cache.put(rules_key, rules_value)
    robots.robots_pattern_to_regex("cache-reset.example", "/private/*")
    key = ("https://cache-reset.example", UNRESTRICTED_HOST_POLICY)
    inflight[key] = object()
    assert len(robots.robots_cache) == 1
    assert pattern_cache.get("cache-reset.example", "/private/*") is not None
    assert key in inflight
    assert process_state.owner_has_state("crawlutron.transport.robots")
    process_state.reset_all_process_state()
    assert len(robots.robots_cache) == 0
    assert not pattern_cache.has_entries()
    assert inflight == {}
    assert not process_state.owner_has_state("crawlutron.transport.robots")


def test_closing_a_store_forgets_its_connection_state_and_process_lock(tmp_path: pathlib.Path) -> None:
    """A closed temp store drops its transaction state and per-path process lock."""
    from crawlutron.storage import safe_db, sqlite_store
    from tests._policy_factories import job_store

    process_locks = vars(sqlite_store)["_PROCESS_LOCKS"]
    store = job_store(tmp_path / "closed.db")
    conn = store._conn
    vars(safe_db)["_state_for"](conn)
    assert vars(safe_db)["_held_state"](conn) is not None
    assert store.lock_key in process_locks
    store.close()
    assert vars(safe_db)["_held_state"](conn) is None, "the closed connection kept transaction state"
    assert not vars(safe_db)["_has"](), "closed connection state was reported as held"
    assert store.lock_key not in process_locks, "the closed store lock stayed in _PROCESS_LOCKS"
