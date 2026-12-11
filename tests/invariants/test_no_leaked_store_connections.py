"""No sqlite3.Connection opened during a test may outlive the session unclosed. Leaked store connections are
the unraisable-ResourceWarning flake family under Python 3.14 finalization: GC closes them at a
nondeterministic moment, so a different invariant test reds each run.
"""

from __future__ import annotations

import asyncio
import re
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager

import pytest

from tests._store_leak_ledger import (
    _LEDGER,
    _LEDGER_LOCK,
    _NO_OWNER,
    _REAL_CONNECT,
    _SESSION_LEDGER,
    _SITES,
    _Owner,
    _tracking_connect,
    live_ledgered_sites,
    live_sites_among,
)
from tests._store_leak_session import (
    LEAK_VERDICT,
    planted_app_owned_leftover,
    planted_fixture_leak_module,
    planted_leak_module,
    run_nested_session,
    write_ini,
)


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


def _connector_of(site: str) -> str:
    """The production frame of a display site: text before the ``<-`` separator."""
    return site.split(" <-", 1)[0]


def test_a_production_store_open_is_attributed_to_its_production_opener(tmp_path) -> None:
    """A store opened through the production door names ``storage/sqlite_store.py``.

    The venv lives inside the repo, so ``/crawlutron/`` also matches pytest's own frames;
    only the ``storage/`` prefix proves the production opener, never ``!= '?'``."""
    from tests._policy_factories import job_store

    before = dict(_SITES)
    store = job_store(tmp_path / "jobs.db")
    try:
        with _LEDGER_LOCK:
            new = {cid: site for cid, site in _SITES.items() if cid not in before}
        connectors = [_connector_of(site) for site in new.values()]
        assert any(c.startswith("storage/sqlite_store.py:") for c in connectors), (
            f"a production store open was not attributed to its production opener: {connectors}"
        )
    finally:
        store.close()
        with _LEDGER_LOCK:
            for cid in new:
                _SESSION_LEDGER.pop(cid, None)
                _SITES.pop(cid, None)


def _sites_still_alive(cids: set[int]) -> set[int]:
    """Subset of ``cids`` whose connection object is still alive (gc.collect first)."""
    with _LEDGER_LOCK:
        tracked = {cid: _SESSION_LEDGER[cid] for cid in cids if cid in _SESSION_LEDGER}
    return set(live_sites_among(tracked))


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
    from tests._store_leak_ledger import _LEDGER, _NO_OWNER, _OWNERS

    with _LEDGER_LOCK:
        before = set(_LEDGER)
    app = fresh_app()
    try:
        with _LEDGER_LOCK:
            owners = {_OWNERS.get(cid, _NO_OWNER) for cid in set(_LEDGER) - before}
        assert owners, "fresh_app opened no connections to measure"
        assert _NO_OWNER not in owners, f"an opener was left unattributed: {owners}"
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


def test_the_sweep_forgets_a_tracked_connection_already_closed() -> None:
    """A closed entry must not outlive its object in the ledger: the sweep forgets it.

    Kills the mutant that only pops what it actually closes: the stale entry then
    stays tracked forever, holding a dead connection alive for the whole session.
    """
    from tests._store_leak_ledger import _APP_FACTORY_OWNER, close_app_factory_connections

    conn = _REAL_CONNECT(":memory:")
    conn.close()
    with _isolated_session_ledger():
        _seed_ledger(conn, _APP_FACTORY_OWNER)
        close_app_factory_connections()
        with _LEDGER_LOCK:
            assert id(conn) not in _SESSION_LEDGER


def test_the_live_scan_never_reports_a_closed_entry() -> None:
    """Identity: the scan reads each tracked entry's own object, not a neighbour by id."""
    open_conn = _REAL_CONNECT(":memory:")
    closed_conn = _REAL_CONNECT(":memory:")
    closed_conn.close()
    try:
        with _isolated_session_ledger():
            _seed_ledger(open_conn, _NO_OWNER)
            _seed_ledger(closed_conn, _NO_OWNER)
            assert live_ledgered_sites() == ["planted leftover"]
    finally:
        open_conn.close()
        with _LEDGER_LOCK:
            _SESSION_LEDGER.pop(id(open_conn), None)
            _SESSION_LEDGER.pop(id(closed_conn), None)


def test_the_per_test_check_names_the_test_that_left_its_connection_open(request, tmp_path) -> None:
    """The leak half: the assertion names the running test, not just a count."""
    from tests._store_leak_hooks import assert_no_live_test_connections

    conn = sqlite3.connect(tmp_path / "leak.db")
    try:
        with pytest.raises(AssertionError, match=request.node.name):
            assert_no_live_test_connections({}, request.node.nodeid, __name__)
    finally:
        conn.close()


def test_the_per_test_check_is_quiet_for_a_test_that_closes_its_own(tmp_path) -> None:
    """The quiet half: a connection opened and closed in the same test is silent."""
    from tests._store_leak_hooks import assert_no_live_test_connections

    conn = sqlite3.connect(tmp_path / "own.db")
    conn.close()
    assert_no_live_test_connections({}, "tests.quiet::test_closes_its_own", __name__)


def test_a_raising_probe_is_a_crash_not_a_leak() -> None:
    """A probe raising anything but ProgrammingError surfaces as itself, never swallowed."""
    from tests._store_leak_hooks import assert_no_live_test_connections

    class RaisingConnection(sqlite3.Connection):
        def execute(self, *args, **kwargs):
            raise sqlite3.OperationalError("database is locked")

    conn = _REAL_CONNECT(":memory:", factory=RaisingConnection)
    try:
        with _isolated_session_ledger():
            _seed_ledger(conn, _Owner(__name__, "test_a_raising_probe_is_a_crash_not_a_leak"))
            with pytest.raises(sqlite3.OperationalError, match="database is locked"):
                assert_no_live_test_connections({}, "tests.crash::test_raising", __name__)
    finally:
        conn.close()
        with _LEDGER_LOCK:
            _SESSION_LEDGER.pop(id(conn), None)


def test_one_gate_never_masks_the_other() -> None:
    """Both failures survive together; either alone is itself; none is no failure."""
    from tests._store_leak_hooks import combined_teardown_failure

    first, second = AssertionError("teardown"), AssertionError("per-test")
    both = combined_teardown_failure(first, second)
    assert isinstance(both, BaseExceptionGroup)
    assert both.exceptions == (first, second)
    assert combined_teardown_failure(first, None) is first
    assert combined_teardown_failure(None, second) is second
    assert combined_teardown_failure(None, None) is None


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

    Kills the mutant that deletes ``assert_no_live_session_connections()`` from
    ``_per_worker_leak_sweep`` (or neuters the fixture): no assertion, no error.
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
    """Under xdist the clean module stays green; the leak reds on the worker that ran it."""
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
    assert "ERROR at teardown of test_leaky" in output, output
    assert LEAK_VERDICT in output, output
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
