"""Session-retention rows for the store-leak hooks, robots state, and per-path store state."""

from __future__ import annotations

import json
import os
import pathlib

from tests._store_leak_ledger import _NO_OWNER, _REAL_CONNECT
from tests._store_leak_session import _isolated_session_ledger, _seed_ledger, run_nested_session, write_ini
from tests._walk_primitives import read_file_text


def test_pruning_closed_connections_leaves_only_live_entries() -> None:
    """The prune door forgets closed rows and keeps open ones in every session table."""
    import tests._store_leak_ledger as ledger

    prune = getattr(ledger, "prune_closed_connections", None)
    assert prune is not None, "the ledger declares no prune_closed_connections door"
    closed = _REAL_CONNECT(":memory:", factory=ledger._RecordedConnection)
    live = _REAL_CONNECT(":memory:")
    closed.close()
    try:
        with _isolated_session_ledger():
            _seed_ledger(closed, _NO_OWNER)
            _seed_ledger(live, _NO_OWNER)
            removed = prune()
            assert removed == 1, f"prune removed {removed}, expected the one closed row"
            assert id(closed) not in ledger._SESSION_LEDGER
            assert id(live) in ledger._SESSION_LEDGER
    finally:
        live.close()
        ledger._forget_connection(live)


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


def pytest_sessionfinish(session, exitstatus):
    pass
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
    """Populated robots pattern/inflight caches are owned by the process-state reset."""
    from crawlutron.runtime import process_state
    from crawlutron.transport import robots
    from tests._policy_factories import UNRESTRICTED_HOST_POLICY

    cache = vars(robots)["_robots_pattern_cache"]
    inflight = vars(robots)["_inflight"]
    robots.robots_pattern_to_regex("cache-reset.example", "/private/*")
    key = ("https://cache-reset.example", UNRESTRICTED_HOST_POLICY)
    inflight[key] = object()
    assert cache.get("cache-reset.example", "/private/*") is not None
    assert key in inflight
    assert process_state.owner_has_state("crawlutron.transport.robots")
    process_state.reset_all_process_state()
    assert not cache.has_entries()
    assert inflight == {}
    assert not process_state.owner_has_state("crawlutron.transport.robots")


def test_closing_a_store_forgets_its_connection_state_and_process_lock(tmp_path: pathlib.Path) -> None:
    """A closed temp store drops its _CONN_STATE row and per-path process lock."""
    from crawlutron.storage import safe_db, sqlite_store
    from tests._policy_factories import job_store

    conn_states = vars(safe_db)["_CONN_STATE"]
    process_locks = vars(sqlite_store)["_PROCESS_LOCKS"]
    store = job_store(tmp_path / "closed.db")
    conn = store._conn
    vars(safe_db)["_state_for"](conn)
    assert conn in conn_states
    assert store.lock_key in process_locks
    store.close()
    assert conn not in conn_states, "the closed connection stayed in _CONN_STATE"
    assert store.lock_key not in process_locks, "the closed store lock stayed in _PROCESS_LOCKS"
