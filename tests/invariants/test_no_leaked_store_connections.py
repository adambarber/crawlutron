"""No sqlite3.Connection opened during a test may outlive the session unclosed. Leaked store connections are
the unraisable-ResourceWarning flake family under Python 3.14 finalization: GC closes them at a
nondeterministic moment, so a different invariant test reds each run.
"""

from __future__ import annotations

import asyncio
import gc
import pathlib
import sqlite3
import sys
from collections.abc import Generator
from contextlib import contextmanager

import pytest

from tests._store_leak_ledger import (
    _LEDGER,
    _LEDGER_LOCK,
    _REAL_CONNECT,
    _SESSION_LEDGER,
    _SITES,
    _tracking_connect,
    live_ledgered_sites,
)
from tests.chokepoint_paths import REPO_ROOT


@pytest.fixture(autouse=True)
def _every_store_connection_a_test_opens_it_closes(monkeypatch, request):
    """Track every sqlite3.connect this test module performs (self-coverage only)."""
    import tests._store_leak_ledger as ledger_mod

    with _LEDGER_LOCK:
        _LEDGER.clear()
    monkeypatch.setattr(sqlite3, "connect", _tracking_connect)
    ledger_mod._CURRENT_TEST = request.node.nodeid
    yield
    ledger_mod._CURRENT_TEST = "?"
    with _LEDGER_LOCK:
        _LEDGER.clear()


def _sites_still_alive(cids: set[int]) -> set[int]:
    """Subset of ``cids`` whose connection object is still alive (gc.collect first)."""
    gc.collect()
    with _LEDGER_LOCK:
        tracked = set(_SESSION_LEDGER)
    alive: set[int] = set()
    for obj in gc.get_objects():
        oid = id(obj)
        if oid in cids and oid in tracked and isinstance(obj, sqlite3.Connection):
            try:
                obj.execute("SELECT 1")
            except sqlite3.ProgrammingError:
                continue
            alive.add(oid)
    return alive


def test_sites_still_alive_excludes_a_connection_closed_under_a_live_track(tmp_path) -> None:
    """A tracked connection is alive until closed; after close the probe's except arm excludes it."""
    conn = _REAL_CONNECT(tmp_path / "closed.db")
    try:
        with _LEDGER_LOCK:
            _SESSION_LEDGER[id(conn)] = conn
        assert _sites_still_alive({id(conn)}) == {id(conn)}
        conn.close()
        assert _sites_still_alive({id(conn)}) == set()
    finally:
        with _LEDGER_LOCK:
            _SESSION_LEDGER.pop(id(conn), None)


def test_the_ledger_records_its_owner_as_module_and_function() -> None:
    """The recorded owner is structured data, not the display string."""
    from crawlutron.service.store_shutdown import close_app_stores
    from tests._app_factory import fresh_app
    from tests._store_leak_ledger import _LEDGER, _NO_OWNER, _OWNERS, _Owner

    with _LEDGER_LOCK:
        before = set(_LEDGER)
    app = fresh_app()
    try:
        with _LEDGER_LOCK:
            owners = {_OWNERS.get(cid, _NO_OWNER) for cid in set(_LEDGER) - before}
        assert _Owner(fresh_app.__module__, fresh_app.__name__) in owners
    finally:
        asyncio.run(close_app_stores(app))


def test_the_sweep_matches_the_real_app_factory_opener() -> None:
    """One equivalence: the declared owner is the real opener's identity."""
    from tests._app_factory import service_app as app_factory
    from tests._store_leak_ledger import _APP_FACTORY_OWNER, _Owner

    assert _APP_FACTORY_OWNER == _Owner(app_factory.__module__, app_factory.__name__)


def _seed_ledger(conn: sqlite3.Connection, owner) -> None:
    """Track ``conn`` for the session with ``owner`` recorded, as a real open would."""
    from tests._store_leak_ledger import _OWNERS, _SESSION_LEDGER, _SITES

    with _LEDGER_LOCK:
        _SESSION_LEDGER[id(conn)] = conn
        _SITES[id(conn)] = "planted leftover"
        _OWNERS[id(conn)] = owner


@contextmanager
def _isolated_session_ledger() -> Generator[None, None, None]:
    """Run one sweep against its own ledger window; the session's entries return after."""
    from tests._store_leak_ledger import _OWNERS, _SESSION_LEDGER, _SITES

    with _LEDGER_LOCK:
        saved_connections = dict(_SESSION_LEDGER)
        saved_sites = dict(_SITES)
        saved_owners = dict(_OWNERS)
        _SESSION_LEDGER.clear()
        _SITES.clear()
        _OWNERS.clear()
    try:
        yield
    finally:
        with _LEDGER_LOCK:
            _SESSION_LEDGER.update(saved_connections)
            _SITES.update(saved_sites)
            _OWNERS.update(saved_owners)


def test_the_sweep_closes_a_connection_its_owner_left_open() -> None:
    from tests._app_factory import service_app as app_factory
    from tests._store_leak_ledger import _REAL_CONNECT, _Owner, close_app_factory_connections

    conn = _REAL_CONNECT(":memory:")
    with _isolated_session_ledger():
        _seed_ledger(conn, _Owner(app_factory.__module__, app_factory.__name__))
        close_app_factory_connections()
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def test_the_sweep_leaves_another_openers_connection_alone() -> None:
    from tests._store_leak_ledger import _Owner, close_app_factory_connections

    def another_opener() -> sqlite3.Connection:
        return sqlite3.connect(":memory:")

    conn = another_opener()
    try:
        with _isolated_session_ledger():
            _seed_ledger(conn, _Owner(another_opener.__module__, another_opener.__name__))
            close_app_factory_connections()
        conn.execute("SELECT 1")
    finally:
        conn.close()
        with _LEDGER_LOCK:
            _SESSION_LEDGER.pop(id(conn), None)
            _SITES.pop(id(conn), None)


def test_the_sweep_tolerates_an_owned_connection_closed_first() -> None:
    from tests._store_leak_ledger import _APP_FACTORY_OWNER, close_app_factory_connections

    conn = _REAL_CONNECT(":memory:")
    conn.close()
    with _isolated_session_ledger():
        _seed_ledger(conn, _APP_FACTORY_OWNER)
        close_app_factory_connections()


async def test_service_app_teardown_closes_every_connection():
    """close_app_stores closes exactly the connections this test's fresh_app
    opened, measured by identity (nodeid attribution), not a gc-sensitive count.
    Uses the per-test ledger delta so connections from sibling fixtures are excluded.
    """
    from crawlutron.service.store_shutdown import close_app_stores
    from tests._app_factory import fresh_app

    with _LEDGER_LOCK:
        before = set(_LEDGER)
    app = fresh_app()
    assert app is not None
    with _LEDGER_LOCK:
        mine = set(_LEDGER) - before
    assert mine, "fresh_app opened no connections to measure"
    await close_app_stores(app)
    assert not _sites_still_alive(mine), (
        f"teardown left the app's connections open: {[_SITES.get(c, '?') for c in _sites_still_alive(mine)]}"
    )


def test_close_app_stores_leaves_zero_live_connections_with_double(monkeypatch):
    """#1698 refuted: with the double installed, close_app_stores leaves zero live
    connections."""
    from crawlutron.service.store_shutdown import close_app_stores
    from tests._app_factory import fresh_app
    from tests._lifespan_doubles import stub_heavy_teardown, track_booted_app

    stub_heavy_teardown(monkeypatch)
    with _LEDGER_LOCK:
        before = set(_LEDGER)
    app = fresh_app()
    assert app is not None
    track_booted_app(app)
    with _LEDGER_LOCK:
        mine = set(_LEDGER) - before
    assert mine, "fresh_app opened no connections to measure"
    asyncio.run(close_app_stores(app))
    assert not _sites_still_alive(mine), (
        f"leaked after close: {[_SITES.get(c, '?') for c in _sites_still_alive(mine)]}"
    )


def _planted_leak_module(directory: pathlib.Path) -> pathlib.Path:
    """A test module that opens one connection through the real door and never closes it."""
    module = directory / "test_planted_leak.py"
    body = "import sqlite3\n\n\ndef test_planted_leak():\n    conn = sqlite3.connect(':memory:')\n"
    module.write_text(body + "    assert conn\n", encoding="utf-8")
    return module


def _run_nested_session(module: pathlib.Path, ini: pathlib.Path, *extra: str) -> tuple[int, str]:
    """Run ``module`` in a fresh pytest session that loads the real suite conftest."""
    from tests._subprocess_helpers import run_cmd

    proc = run_cmd(
        [
            sys.executable,
            "-m",
            "pytest",
            str(module),
            "-p",
            "tests.conftest",
            "-c",
            str(ini),
            "-p",
            "no:cacheprovider",
            *extra,
            "-q",
        ],
        cwd=REPO_ROOT,
        capture=True,
    )
    return proc.returncode, proc.stdout + proc.stderr


_PROBE_INI = "[pytest]\nasyncio_mode = auto\nasyncio_default_fixture_loop_scope = function\n"


def _write_ini(directory: pathlib.Path) -> pathlib.Path:
    ini = directory / "probe.ini"
    ini.write_text(_PROBE_INI, encoding="utf-8")
    return ini


_LEAK_VERDICT = "sqlite3.Connection object(s) opened by this session were never closed"


def test_a_leak_reds_the_session_sweep_fixture_at_teardown(tmp_path):
    """The pin the fixture lacked: a planted leak reds at TEARDOWN, naming the nodeid.

    Kills the mutant that deletes ``assert_no_live_session_connections()`` from
    ``_per_worker_leak_sweep`` (or neuters the fixture): no assertion, no error.
    """
    module = _planted_leak_module(tmp_path)
    code, output = _run_nested_session(module, _write_ini(tmp_path))
    assert code == 1, output
    assert "ERROR at teardown of test_planted_leak" in output, output
    assert _LEAK_VERDICT in output, output
    assert "test_planted_leak.py::test_planted_leak" in output, output


def test_a_sibling_workers_leak_is_attributed_to_its_own_nodeid(tmp_path):
    """Under xdist the clean module stays green; the leak reds on the worker that ran it."""
    (tmp_path / "test_leaky_module.py").write_text(
        "import sqlite3\n\n\ndef test_leaky():\n    conn = sqlite3.connect(':memory:')\n    assert conn\n",
        encoding="utf-8",
    )
    (tmp_path / "test_clean_module.py").write_text(
        "import sqlite3\n\n\ndef test_clean():\n    sqlite3.connect(':memory:').close()\n",
        encoding="utf-8",
    )
    code, output = _run_nested_session(tmp_path, _write_ini(tmp_path), "-n", "2")
    assert code == 1, output
    assert "ERROR at teardown of test_leaky" in output, output
    assert _LEAK_VERDICT in output, output
    assert "test_leaky_module.py::test_leaky" in output, output
    assert output.count("ERROR at teardown") == 1, output


def test_the_sweep_is_quiet_when_the_planted_connection_is_closed_first(tmp_path):
    """Distinguishes leak-present from fixture-not-executed: a closed connection stays green."""
    module = tmp_path / "test_planted_leak.py"
    module.write_text(
        "import sqlite3\n\n\ndef test_planted_leak():\n"
        "    conn = sqlite3.connect(':memory:')\n    conn.close()\n    assert conn\n",
        encoding="utf-8",
    )
    code, output = _run_nested_session(module, _write_ini(tmp_path))
    assert code == 0, output
    assert _LEAK_VERDICT not in output, output


_APP_OWNED_LEFTOVER = (
    "import sqlite3\n\n"
    "from tests._store_leak_ledger import _APP_FACTORY_OWNER, _OWNERS, _SESSION_LEDGER\n\n"
    "_LEFTOVER = sqlite3.connect(':memory:')\n"
    "_SESSION_LEDGER[id(_LEFTOVER)] = _LEFTOVER\n"
    "_OWNERS[id(_LEFTOVER)] = _APP_FACTORY_OWNER\n\n\n"
    "def test_leftover_is_recovered():\n    assert _LEFTOVER\n"
)


def test_the_sweep_runs_and_recovers_the_app_factorys_leftover(tmp_path):
    """Separates 'fixture never ran' from 'assert removed': only a running sweep closes this."""
    module = tmp_path / "test_app_owned_leftover.py"
    module.write_text(_APP_OWNED_LEFTOVER, encoding="utf-8")
    code, output = _run_nested_session(module, _write_ini(tmp_path))
    assert code == 0, output
    assert _LEAK_VERDICT not in output, output


def test_the_ledger_catches_a_leaked_connection(tmp_path):
    """A connection opened through the real connect door and never closed is named by the sweep."""
    conn = sqlite3.connect(tmp_path / "leak.db")
    try:
        with pytest.raises(
            AssertionError, match=r"never closed at.*test_the_ledger_catches_a_leaked_connection"
        ):
            from tests.conftest import assert_no_live_session_connections

            assert_no_live_session_connections()
    finally:
        conn.close()
        with _LEDGER_LOCK:
            _SESSION_LEDGER.pop(id(conn), None)
            _SITES.pop(id(conn), None)


def test_the_ledger_attributes_an_opener_by_frame_identity_not_a_path(tmp_path):
    """A ``tests``-named module that is not under a ``/tests/`` path still gets attributed."""
    import importlib.util

    source = tmp_path / "elsewhere.py"
    source.write_text(_OPENER_SOURCE, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("tests.somewhere_else", source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    conn = module.opener(tmp_path / "owned.db")
    try:
        with _LEDGER_LOCK:
            site = _SITES[id(conn)]
        assert "<- ?" not in site, f"a tests-named opener outside a /tests/ path was not attributed: {site}"
        assert "tests.somewhere_else:opener" in site, site
    finally:
        conn.close()


_OPENER_SOURCE = """import sqlite3


def opener(path):
    return sqlite3.connect(path)
"""


__all__ = ["live_ledgered_sites", "test_the_ledger_catches_a_leaked_connection"]
