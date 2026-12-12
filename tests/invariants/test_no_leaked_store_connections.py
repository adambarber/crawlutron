"""No sqlite3.Connection opened during a test may outlive the session unclosed. Leaked store connections are
the unraisable-ResourceWarning flake family under Python 3.14 finalization: GC closes them at a
nondeterministic moment, so a different invariant test reds each run.
"""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

from tests._store_leak_ledger import (
    _LEDGER,
    _LEDGER_LOCK,
    _NO_OWNER,
    _REAL_CONNECT,
    _SESSION_LEDGER,
    _SITES,
    _Owner,
    live_ledgered_sites,
    live_sites_among,
    open_at_teardown,
    still_executing,
)
from tests._store_leak_session import _isolated_session_ledger, _seed_ledger


def _connector_of(site: str) -> str:
    """The production frame of a display site: text before the ``<-`` separator."""
    return site.split(" <-", 1)[0]


def test_a_production_store_open_is_attributed_to_its_production_opener(tmp_path) -> None:
    """A store opened through the production door names ``storage/sqlite_store.py``.

    The store's own live connection is the subject: its id is read back to that
    same object before the opener is trusted, never a reused connection id.
    """
    from tests._policy_factories import job_store

    with _isolated_session_ledger():
        store = job_store(tmp_path / "jobs.db")
        try:
            with _LEDGER_LOCK:
                tracked = _SESSION_LEDGER.get(id(store._conn))
                site = _SITES.get(id(store._conn), "?")
            assert tracked is store._conn and _connector_of(site).startswith("storage/sqlite_store.py:"), (
                f"the store open was not attributed to its opener: {tracked is store._conn}, {site}"
            )
        finally:
            store.close()


def _sites_still_alive(cids: set[int]) -> set[int]:
    """Subset of ``cids`` the gc-first session probe still reports executing."""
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


def test_the_sweep_buckets_a_cross_thread_connection_red_without_aborting() -> None:
    """F5: the sweep's own close cannot abort the hook chain. A cross-thread
    refusal leaves the connection tracked, so the verdict buckets it RED."""
    import threading

    from tests._store_leak_ledger import (
        _APP_FACTORY_OWNER,
        _OWNERS,
        _STORE_REFS,
        close_app_factory_connections,
    )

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
        with _isolated_session_ledger():
            _seed_ledger(opened[0], _APP_FACTORY_OWNER)
            close_app_factory_connections()  # must not raise from this thread
            verdict = open_at_teardown()
            assert verdict.red, f"the cross-thread connection was not bucketed red: {verdict}"
    finally:
        release.set()
        thread.join()
        with _LEDGER_LOCK:
            for table in (_SESSION_LEDGER, _SITES, _OWNERS, _STORE_REFS):
                table.pop(id(opened[0]), None)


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


def _still_open(cids: set[int]) -> set[int]:
    """Subset of ``cids`` still executing, read WITHOUT gc.

    The ledger's strong references hold every object, so nothing here can be
    finalized behind the check: open means the door never closed it.
    """
    with _LEDGER_LOCK:
        tracked = {cid: _SESSION_LEDGER[cid] for cid in cids if cid in _SESSION_LEDGER}
    return {cid for cid, conn in tracked.items() if still_executing(conn)}


def _closeable_sites(app) -> dict[str, object]:
    """Every app-state value with a close door, plus the cookie jar's shared store.

    Derived, never a hand-kept roster: a store the door forgets is exactly a
    closeable state it never closed. A fresh app opens seven, so empty fails.
    """
    sites: dict[str, object] = {
        name: value for name, value in vars(app.state)["_state"].items() if hasattr(value, "close")
    }
    cookie_store = getattr(getattr(app.state, "cookie_jar", None), "store", None)
    if cookie_store is not None:
        sites["cookie_jar.store"] = cookie_store
    assert sites, "the app exposed no closeable state to measure"
    return sites


def _attached_lifecycles(sites: dict[str, object]) -> list[str]:
    """Names whose bound GC finalizer is still armed after the door.

    The handle has no public accessor, so it is read by name; it is the
    store's own bookkeeping, never a call reach.
    """
    return [name for name, store in sites.items() if getattr(store, "_lifecycle", None) is not None]


async def test_service_app_teardown_closes_every_connection() -> None:
    """close_app_stores closes every store this test's fresh_app opened, held.

    Held, a dropped store's finalizer cannot run, so an open connection means the
    door never closed it; a second verdict names stores closed without detaching.
    """
    from crawlutron.service.store_shutdown import close_app_stores
    from crawlutron.storage.coordination_cookies import SharedCookieStore
    from crawlutron.transport.cookie_jar import CookieJar
    from tests._app_factory import fresh_app

    with _LEDGER_LOCK:
        before = set(_LEDGER)
    app = fresh_app()
    app.state.cookie_jar = CookieJar(SharedCookieStore(str(app.state.job_store.db_path)))
    sites = _closeable_sites(app)
    with _LEDGER_LOCK:
        mine = set(_LEDGER) - before
    assert mine, "fresh_app opened no connections to measure"
    await close_app_stores(app)
    still_open = _still_open(mine)
    assert not still_open, (
        f"the shutdown door dropped {len(still_open)} store connection(s) without closing them: "
        f"{[_SITES.get(cid, '?') for cid in sorted(still_open)]}"
    )
    attached = _attached_lifecycles(sites)
    assert not attached, (
        f"the shutdown door closed these stores but left their finalizers attached: {attached}"
    )


def test_a_dropped_store_reads_open_where_a_closed_one_reads_quiet() -> None:
    """The door's two verdicts, proved independent of gc: drop stays open, close is quiet.

    A gc-first probe cannot see the difference -- collection runs the finalizer
    before it reads -- so this row holds the store and never collects.
    """
    from crawlutron.service.store_shutdown import close_app_stores
    from tests._app_factory import fresh_app

    app = fresh_app()
    store = app.state.result_store
    conn_id = id(store._conn)
    try:
        del app.state.result_store
        assert _still_open({conn_id}) == {conn_id}, "a dropped store read as closed"
        store.close()
        assert _still_open({conn_id}) == set(), "a closed store read as open"
    finally:
        asyncio.run(close_app_stores(app))


def test_a_closed_connection_is_quiet_and_a_crash_surfaces() -> None:
    """Two failure modes, two verdicts: ProgrammingError is a close, anything else is a crash."""

    class LockedConnection(sqlite3.Connection):
        def execute(self, *args, **kwargs):
            raise sqlite3.OperationalError("database is locked")

    closed = _REAL_CONNECT(":memory:")
    closed.close()
    crashing = _REAL_CONNECT(":memory:", factory=LockedConnection)
    try:
        assert still_executing(closed) is False
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            still_executing(crashing)
    finally:
        crashing.close()


def test_the_sweep_lets_gc_finish_a_dropped_store_instead_of_reding(tmp_path) -> None:
    """QUIET: a dropped store only a cycle keeps reachable is pending cleanup.

    Refcounting cannot free a cycle, so only the sweep's collect runs the
    finalizer; deleting that collect reports a false leak.
    """
    from tests._policy_factories import job_store

    store = job_store(tmp_path / "cyclic.db")
    conn = store._conn
    cycle: list[object] = [store]
    cycle.append(cycle)
    del store, cycle
    with _isolated_session_ledger():
        _seed_ledger(conn, _NO_OWNER)
        assert live_ledgered_sites() == []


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


def test_a_frame_outside_the_package_is_not_attributed_by_path_text(tmp_path) -> None:
    """A foreign tree whose path contains the package's name is not this package.

    Mutant killer: the old ``/crawlutron/`` substring split attributed it.
    """
    import importlib.util

    source = tmp_path / "crawlutron" / "fake.py"
    source.parent.mkdir()
    source.write_text(_FOREIGN_OPENER_SOURCE, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("crawlutron.fake", source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    conn = module.opener()
    try:
        with _LEDGER_LOCK:
            site = _SITES[id(conn)]
        assert site.startswith("? <-"), f"a foreign frame was attributed as this package: {site}"
        assert "fake.py" not in site, site
    finally:
        conn.close()


_FOREIGN_OPENER_SOURCE = """import sqlite3


def opener():
    return sqlite3.connect(':memory:')
"""


_OPENER_SOURCE = """import sqlite3


def opener(path):
    return sqlite3.connect(path)
"""


__all__ = ["live_ledgered_sites", "test_the_ledger_catches_a_leaked_connection"]
