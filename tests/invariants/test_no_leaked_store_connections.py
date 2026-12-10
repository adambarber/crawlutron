"""No sqlite3.Connection opened during a test may outlive the session unclosed. Leaked store connections are
the unraisable-ResourceWarning flake family under Python 3.14 finalization: GC closes them at a
nondeterministic moment, so a different invariant test reds each run.
"""

from __future__ import annotations

import gc
import sqlite3
import sys
import threading
from dataclasses import dataclass
from types import FrameType

import pytest


@dataclass(frozen=True, slots=True)
class OpenSite:
    """Who opened a tracked connection, recorded at the connect door.
    Identity is module:function -- a moved line is the same owner."""

    connector: str
    caller: str
    test: str

    def describe(self) -> str:
        return f"{self.connector} <- {self.caller} [{self.test}]"


_LEDGER_LOCK = threading.Lock()
_LEDGER: dict[int, sqlite3.Connection] = {}  # per-test: strong refs, anti-finalize
_SESSION_LEDGER: dict[int, sqlite3.Connection] = {}  # whole session: the sweep's input
_SITES: dict[int, OpenSite] = {}  # connection id -> recorded owner identity
_CURRENT_TEST: str = "?"  # the running test's nodeid, set by the conftest fixture
_REAL_CONNECT = sqlite3.connect


def _identity(frame: FrameType) -> str:
    return f"{frame.f_globals.get('__name__', '?')}:{frame.f_code.co_name}"


def _open_site(start: FrameType) -> OpenSite:
    connector = caller = "?"
    frame: FrameType | None = start
    while frame is not None:
        module = frame.f_globals.get("__name__", "")
        is_test = "/tests/" in frame.f_code.co_filename
        if is_test and caller == "?":
            caller = _identity(frame)
        if not is_test and connector == "?" and not module.startswith(("_pytest", "pluggy")):
            connector = _identity(frame)
        frame = frame.f_back
    return OpenSite(connector=connector, caller=caller, test=_CURRENT_TEST)


def close_owner_connections(owner: str) -> int:
    """Close and forget every tracked connection whose recorded caller IS ``owner``."""
    closed = 0
    with _LEDGER_LOCK:
        for cid, conn in list(_SESSION_LEDGER.items()):
            site = _SITES.get(cid)
            if site is None or site.caller != owner:
                continue
            try:
                conn.execute("SELECT 1")
            except sqlite3.ProgrammingError:
                pass
            else:
                conn.close()
                closed += 1
            _SESSION_LEDGER.pop(cid, None)
            _SITES.pop(cid, None)
    return closed


def _tracking_connect(*args, **kwargs):
    conn = _REAL_CONNECT(*args, **kwargs)
    site = _open_site(sys._getframe(1))
    with _LEDGER_LOCK:
        _LEDGER[id(conn)] = conn
        _SESSION_LEDGER[id(conn)] = conn
        _SITES[id(conn)] = site
    return conn


def live_ledgered_sites() -> list[str]:
    """Open-site attribution of every session-tracked connection still executing.

    ``gc.collect()`` first: finalize-registered stores close exactly here, so
    what remains live after collection is a real leak, not pending cleanup."""
    gc.collect()
    with _LEDGER_LOCK:
        tracked = dict(_SESSION_LEDGER)
    alive: list[str] = []
    wanted = set(tracked)
    for obj in gc.get_objects():
        if id(obj) in wanted and isinstance(obj, sqlite3.Connection):
            try:
                obj.execute("SELECT 1")
            except sqlite3.ProgrammingError:
                continue
            site = _SITES.get(id(obj))
            alive.append(site.describe() if site is not None else "?")
    return alive


@pytest.fixture(autouse=True)
def _every_store_connection_a_test_opens_it_closes(monkeypatch, request):
    """Track every sqlite3.connect this test module performs (self-coverage only)."""
    global _CURRENT_TEST

    with _LEDGER_LOCK:
        _LEDGER.clear()
    monkeypatch.setattr(sqlite3, "connect", _tracking_connect)
    _CURRENT_TEST = request.node.nodeid
    yield
    _CURRENT_TEST = "?"
    with _LEDGER_LOCK:
        _LEDGER.clear()


def test_the_ledger_catches_a_leaked_connection(tmp_path):
    """A connection opened through the real door and never closed is named by the sweep."""
    conn = sqlite3.connect(tmp_path / "leak.db")
    try:
        with pytest.raises(AssertionError, match="test_the_ledger_catches_a_leaked_connection"):
            from tests.conftest import assert_no_live_session_connections

            assert_no_live_session_connections()
    finally:
        conn.close()
        with _LEDGER_LOCK:
            _SESSION_LEDGER.pop(id(conn), None)
            _SITES.pop(id(conn), None)


def test_a_tracked_connection_records_its_owner_identity(request, tmp_path):
    """The connect door records module:function identities, never line numbers."""
    conn = sqlite3.connect(tmp_path / "owned.db")
    try:
        with _LEDGER_LOCK:
            site = _SITES[id(conn)]
        assert site.caller == f"{__name__}:{request.function.__name__}"
        assert site.test == request.node.nodeid
    finally:
        conn.close()


def test_the_owner_close_sweeps_by_recorded_identity(tmp_path):
    """Exact owner identity closes exactly its connection; a sibling survives."""
    mine = sqlite3.connect(tmp_path / "mine.db")
    already_closed = sqlite3.connect(tmp_path / "closed.db")
    already_closed.close()
    other = _REAL_CONNECT(tmp_path / "other.db")
    with _LEDGER_LOCK:
        _SESSION_LEDGER[id(other)] = other
        _SITES[id(other)] = OpenSite(connector="?", caller="tests.someone_else:helper", test="planted")
    try:
        with _LEDGER_LOCK:
            owner = _SITES[id(mine)].caller
        assert _describe({id(other)}) == ["? <- tests.someone_else:helper [planted]"]
        assert _sites_still_alive({id(mine)}) == {id(mine)}
        assert close_owner_connections(owner) == 1
        with _LEDGER_LOCK:
            assert id(already_closed) not in _SESSION_LEDGER
        with pytest.raises(sqlite3.ProgrammingError):
            mine.execute("SELECT 1")
        assert close_owner_connections(owner) == 0
        assert close_owner_connections("tests.someone") == 0
        assert close_owner_connections("tests.someone_else:helper") == 1
        with pytest.raises(sqlite3.ProgrammingError):
            other.execute("SELECT 1")
    finally:
        with _LEDGER_LOCK:
            for cid in (id(mine), id(already_closed), id(other)):
                _SESSION_LEDGER.pop(cid, None)
                _SITES.pop(cid, None)


def _describe(cids: set[int]) -> list[str]:
    """Recorded attribution for ``cids``, for failure messages."""
    with _LEDGER_LOCK:
        return [site.describe() if (site := _SITES.get(cid)) else "?" for cid in sorted(cids)]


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
        f"teardown left the app's connections open: {_describe(_sites_still_alive(mine))}"
    )


def test_close_app_stores_leaves_zero_live_connections_with_double(monkeypatch):
    """#1698 refuted: with the double installed, close_app_stores leaves zero live
    connections."""
    import asyncio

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
    assert not _sites_still_alive(mine), f"leaked after close: {_describe(_sites_still_alive(mine))}"


__all__ = ["close_owner_connections", "live_ledgered_sites", "test_the_ledger_catches_a_leaked_connection"]
