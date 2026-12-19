"""The sqlite connection ledger: every connection a test opens, with its owner.

A leaked store connection is GC-closed at a nondeterministic moment under
Python 3.14 finalization, redding a different invariant test each run (#838).
"""

from __future__ import annotations

import gc
import itertools
import pathlib
import sqlite3
import sys
import threading
import weakref
from collections.abc import Generator
from contextlib import contextmanager
from types import FrameType
from typing import NamedTuple

_LEDGER_LOCK = threading.Lock()
_GENERATION = itertools.count(1)
_LEDGER: dict[int, sqlite3.Connection] = {}  # per-test: strong refs, anti-finalize
_SESSION_LEDGER: dict[int, sqlite3.Connection] = {}  # whole session: the sweep's input
_SITES: dict[int, str] = {}  # connection id -> open site (attribution)
_OWNERS: dict[int, _Owner] = {}  # connection id -> structured owner (identity sweeps)
_STORE_REFS: dict[int, weakref.ref[object]] = {}  # connection id -> owning store, weakly
_CURRENT_TEST: str = "?"  # the running test's nodeid, set by the conftest fixture
_REAL_CONNECT = sqlite3.connect


class _Owner(NamedTuple):
    """Who opened a tracked connection: module and function, never a line."""

    caller_module: str
    caller_function: str


_NO_OWNER = _Owner("?", "?")
#: The module app's store construction: the only opener the session sweep recovers.
_APP_FACTORY_OWNER = _Owner("tests._app_factory", "service_app")


def _open_site() -> str:
    """The opening site as display text: production frame <- innermost tests frame.

    The running nodeid is named only when it agrees with the opener's frames, so a
    leaked thread's late open never charges the innocent test that is running (#584).
    """
    frame: FrameType | None = sys._getframe()
    caller = connector = "?"
    caller_module = ""
    while frame is not None:
        module = str(frame.f_globals.get("__name__", ""))
        if module != __name__:
            if module.split(".")[0] == "tests":
                if caller == "?":
                    caller = f"{module}:{frame.f_code.co_name}"
                    caller_module = module
            elif connector == "?":
                relative = _package_relative(frame.f_code.co_filename)
                if relative is not None:
                    connector = f"{relative}:{frame.f_lineno}"
        frame = frame.f_back
    if not _names_the_opener(caller_module):
        return f"{connector} <- {caller}"
    return f"{connector} <- {caller} [{_CURRENT_TEST}]"


_PACKAGE_ROOT: pathlib.Path | None = None


def _package_relative(filename: str) -> str | None:
    """``filename`` relative to the live package root, when it is under it.

    Derived from the imported package's own location, never a checkout-path
    substring: a venv or sibling tree containing the name must not match.
    """
    global _PACKAGE_ROOT
    if _PACKAGE_ROOT is None:
        import crawlutron

        _PACKAGE_ROOT = pathlib.Path(crawlutron.__file__).resolve().parent
    try:
        return str(pathlib.Path(filename).resolve().relative_to(_PACKAGE_ROOT))
    except ValueError:
        return None


def _names_the_opener(caller_module: str) -> bool:
    """Whether the running test may be named beside this opener.

    Only the opener's own thread is reliable: a foreign thread (a leaked one)
    has its own frames, and the process-global running nodeid is another test's.
    """
    if _CURRENT_TEST == "?":
        return False
    if threading.current_thread() is not threading.main_thread():
        return False
    if not caller_module:
        return True
    if caller_module.rsplit(".", 1)[-1].startswith("_"):
        return True  # support machinery: the running test is the best attribution
    running_module = _CURRENT_TEST.split("::")[0].removesuffix(".py").replace("/", ".")
    return caller_module == running_module


def _open_owner() -> _Owner:
    """The innermost ``tests`` frame outside this module, walking frame identity, never a path."""
    frame: FrameType | None = sys._getframe()
    while frame is not None:
        module = str(frame.f_globals.get("__name__", ""))
        if module != __name__ and module.split(".")[0] == "tests":
            return _Owner(caller_module=module, caller_function=frame.f_code.co_name)
        frame = frame.f_back
    return _NO_OWNER


def _owning_store() -> weakref.ref[object] | None:
    """The nearest storage ``self`` above the connect call, held weakly.

    Only storage frames are read: reading f_locals materializes a snapshot on the
    frame, and doing that to a long-lived caller frame would keep the store alive.
    """
    frame: FrameType | None = sys._getframe()
    while frame is not None:
        if str(frame.f_globals.get("__name__", "")).startswith("crawlutron.storage"):
            candidate = frame.f_locals.get("self")
            if candidate is not None:
                try:
                    return weakref.ref(candidate)
                except TypeError:
                    return None
        frame = frame.f_back
    return None


class _RecordedConnection(sqlite3.Connection):
    """A tracked connection carrying its own record: opener thread and close state.

    The record lives on the object, so it dies with it: no id-keyed table whose
    cleanup every pop site must remember (a recycled id can never inherit it).
    """

    opener_thread: int = -1
    recorded_closed: bool = False
    closing: bool = False
    ledger_generation: int = 0

    def _close_raw(self) -> None:
        super().close()

    def close(self) -> None:
        self.closing = True
        try:
            self._close_raw()
        except BaseException:
            self.closing = False
            raise
        self.__dict__.pop("_crawlutron_txn_state", None)
        self.recorded_closed = True
        _forget_connection(self)


def _tracking_connect(*args, **kwargs):
    if len(args) < 6:
        provided = kwargs.get("factory")
        if provided is None or getattr(provided, "_crawlutron_store_connection", False):
            kwargs["factory"] = _RecordedConnection
    conn = _REAL_CONNECT(*args, **kwargs)
    if not isinstance(conn, _RecordedConnection):
        conn.close()
        raise AssertionError(
            f"connection factory {type(conn).__qualname__} bypasses the leak ledger: "
            "the tracked door must produce a _RecordedConnection"
        )
    conn.opener_thread = threading.get_ident()
    conn.ledger_generation = next(_GENERATION)
    site = _open_site()
    owner = _open_owner()
    store_ref = _owning_store()
    with _LEDGER_LOCK:
        _LEDGER[id(conn)] = conn
        _SESSION_LEDGER[id(conn)] = conn
        _SITES[id(conn)] = site
        _OWNERS[id(conn)] = owner
        if store_ref is None:
            _STORE_REFS.pop(id(conn), None)
        else:
            _STORE_REFS[id(conn)] = store_ref
    return conn


def ledger_identity(conn: sqlite3.Connection) -> tuple[int, int | None]:
    """Identity plus creation generation: a reused id can never impersonate an older entry."""
    return (id(conn), getattr(conn, "ledger_generation", None))


def session_identities() -> frozenset[tuple[int, int | None]]:
    """Bounded identity snapshot of the session ledger: no strong connection refs."""
    with _LEDGER_LOCK:
        return frozenset(ledger_identity(conn) for conn in _SESSION_LEDGER.values())


def still_executing(conn: sqlite3.Connection) -> bool:
    """True while tracked ``conn`` is neither closed nor closing; raw fixtures probe by SQL.

    A tracked connection answers from its own record, never SQL, because a
    concurrent finalizer close on another thread segfaults a probe mid-query.
    """
    if isinstance(conn, _RecordedConnection):
        return not (conn.recorded_closed or conn.closing)
    opener = getattr(conn, "opener_thread", -1)
    if opener != -1 and opener != threading.get_ident():
        return True
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError as exc:
        return "closed" not in str(exc)
    return True


def _recorded_closed(conn: sqlite3.Connection) -> bool:
    """Whether ``conn`` is a tracked connection whose own close record says closed."""
    return isinstance(conn, _RecordedConnection) and conn.recorded_closed


def live_sites_among(tracked: dict[int, sqlite3.Connection]) -> dict[int, str]:
    """Open-site attribution for those of ``tracked`` still executing, by id.

    A ledger of only recorded-closed connections returns empty without collecting;
    any unclosed or unknown entry keeps the collect.
    """
    if not tracked:
        return {}
    if all(_recorded_closed(conn) for conn in tracked.values()):
        return {}
    gc.collect()
    with _LEDGER_LOCK:
        sites = {cid: _SITES.get(cid) for cid in tracked}
    alive: dict[int, str] = {}
    for cid, conn in tracked.items():
        if not still_executing(conn):
            continue
        site = sites[cid]
        alive[cid] = site if site is not None else "?"
    return alive


def live_ledgered_sites() -> list[str]:
    """Open-site attribution of every session-tracked connection still executing.

    ``gc.collect()`` first: finalize-registered stores close exactly here, so
    what remains live after collection is a real leak, not pending cleanup."""
    with _LEDGER_LOCK:
        tracked = dict(_SESSION_LEDGER)
    return list(live_sites_among(tracked).values())


class TeardownVerdict(NamedTuple):
    """The session sweep's buckets: what could still close each connection it saw."""

    owned_open: tuple[str, ...]
    unclosed_after_finalize: tuple[str, ...]
    finalized: int
    closed: int

    @property
    def red(self) -> tuple[str, ...]:
        """Every connection that stayed open: with an owner, or without a working finalizer."""
        return self.owned_open + self.unclosed_after_finalize

    def message(self) -> str:
        """The failure text: one line per red bucket, each naming its mechanism."""
        details = []
        if self.owned_open:
            details.append(f"OWNED_OPEN (owning store alive, connection open): {list(self.owned_open)}")
        if self.unclosed_after_finalize:
            details.append(
                f"UNCLOSED_AFTER_FINALIZE (owner gone, no finalizer closed it): "
                f"{list(self.unclosed_after_finalize)}"
            )
        return (
            f"{len(self.red)} sqlite3.Connection object(s) opened by this session were never "
            f"closed at: {'; '.join(details)}"
        )


def open_at_teardown() -> TeardownVerdict:
    """Bucket every session-tracked connection by who could still close it.

    One collect finalizes cycle-held stores (FINALIZED, quiet); what survives is
    red: OWNED_OPEN for a live owner, UNCLOSED_AFTER_FINALIZE without one.
    """
    with _LEDGER_LOCK:
        tracked = dict(_SESSION_LEDGER)
        refs = {cid: _STORE_REFS.get(cid) for cid in tracked}
        sites = {cid: _SITES.get(cid) or "?" for cid in tracked}
    open_before = {cid: conn for cid, conn in tracked.items() if still_executing(conn)}
    closed = len(tracked) - len(open_before)
    gc.collect()
    owned_open: list[str] = []
    unclosed_after_finalize: list[str] = []
    finalized = 0
    for cid, conn in open_before.items():
        if not still_executing(conn):
            finalized += 1
            continue
        ref = refs[cid]
        owner = ref() if ref is not None else None
        if owner is not None:
            owned_open.append(
                f"{sites[cid]} [owner {type(owner).__module__}.{type(owner).__qualname__} alive]"
            )
        else:
            unclosed_after_finalize.append(f"{sites[cid]} [owner gone, finalizer did not close]")
    return TeardownVerdict(tuple(owned_open), tuple(unclosed_after_finalize), finalized, closed)


@contextmanager
def _cross_thread_connection(
    factory: type[sqlite3.Connection] | None = None,
) -> Generator[tuple[sqlite3.Connection, threading.Event], None, None]:
    """A connection opened on another thread, held open until the caller sets the event."""
    opened: list[sqlite3.Connection] = []
    ready, release = threading.Event(), threading.Event()

    def opener() -> None:
        if factory is None:
            opened.append(sqlite3.connect(":memory:"))
        else:
            opened.append(sqlite3.connect(":memory:", factory=factory))
        ready.set()
        release.wait()
        opened[0].close()

    thread = threading.Thread(target=opener)
    thread.start()
    try:
        assert ready.wait(timeout=10), "the opener thread never produced a connection"
        yield opened[0], release
    finally:
        release.set()
        thread.join()


def _forget_connection(conn: sqlite3.Connection) -> None:
    """Drop every session record of ``conn``: one door, so no table keeps a stale id."""
    cid = id(conn)
    with _LEDGER_LOCK:
        _LEDGER.pop(cid, None)
        _SESSION_LEDGER.pop(cid, None)
        _SITES.pop(cid, None)
        _OWNERS.pop(cid, None)
        _STORE_REFS.pop(cid, None)


def prune_closed_connections() -> int:
    """Forget every session-tracked connection whose own close record says closed."""
    with _LEDGER_LOCK:
        tracked = list(_SESSION_LEDGER.values())
    closed = [conn for conn in tracked if _recorded_closed(conn)]
    for conn in closed:
        _forget_connection(conn)
    return len(closed)


def close_app_factory_connections() -> None:
    """Close every open connection the app factory left, forgetting each entry.

    A tracked connection already closed is forgotten too: a stale entry
    outlives its object and would keep the sweep's input dishonest.
    """
    with _LEDGER_LOCK:
        entries = [
            (cid, conn)
            for cid, conn in _SESSION_LEDGER.items()
            if _OWNERS.get(cid, _NO_OWNER) == _APP_FACTORY_OWNER
        ]
    for _, conn in entries:
        if still_executing(conn):
            try:
                conn.close()
            except sqlite3.ProgrammingError:
                # A cross-thread refusal: the connection is still a leak. Keep it
                # tracked so the verdict buckets it RED, and never abort the hook.
                continue
        _forget_connection(conn)


__all__ = [
    "close_app_factory_connections",
    "live_ledgered_sites",
    "live_sites_among",
    "prune_closed_connections",
]
