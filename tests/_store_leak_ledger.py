"""The sqlite connection ledger: every connection a test opens, with its owner.

A leaked store connection is GC-closed at a nondeterministic moment under
Python 3.14 finalization, redding a different invariant test each run (#838).
"""

from __future__ import annotations

import gc
import sqlite3
import sys
import threading
from types import FrameType
from typing import NamedTuple

_LEDGER_LOCK = threading.Lock()
_LEDGER: dict[int, sqlite3.Connection] = {}  # per-test: strong refs, anti-finalize
_SESSION_LEDGER: dict[int, sqlite3.Connection] = {}  # whole session: the sweep's input
_SITES: dict[int, str] = {}  # connection id -> open site (attribution)
_OWNERS: dict[int, _Owner] = {}  # connection id -> structured owner (identity sweeps)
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
    """The opening site as display text: innermost production frame <- innermost tests frame."""
    frame: FrameType | None = sys._getframe()
    caller = connector = "?"
    while frame is not None:
        module = str(frame.f_globals.get("__name__", ""))
        if module != __name__:
            if module.split(".")[0] == "tests":
                if caller == "?":
                    caller = f"{module}:{frame.f_code.co_name}"
            elif connector == "?" and "/crawlutron/" in frame.f_code.co_filename:
                connector = f"{frame.f_code.co_filename.split('/crawlutron/')[-1]}:{frame.f_lineno}"
        frame = frame.f_back
    return f"{connector} <- {caller} [{_CURRENT_TEST}]"


def _open_owner() -> _Owner:
    """The innermost ``tests`` frame outside this module, walking frame identity, never a path."""
    frame: FrameType | None = sys._getframe()
    while frame is not None:
        module = str(frame.f_globals.get("__name__", ""))
        if module != __name__ and module.split(".")[0] == "tests":
            return _Owner(caller_module=module, caller_function=frame.f_code.co_name)
        frame = frame.f_back
    return _NO_OWNER


def _tracking_connect(*args, **kwargs):
    conn = _REAL_CONNECT(*args, **kwargs)
    site = _open_site()
    owner = _open_owner()
    with _LEDGER_LOCK:
        _LEDGER[id(conn)] = conn
        _SESSION_LEDGER[id(conn)] = conn
        _SITES[id(conn)] = site
        _OWNERS[id(conn)] = owner
    return conn


def still_executing(conn: sqlite3.Connection) -> bool:
    """True while ``conn`` can still run a statement, i.e. it was never closed."""
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return False
    return True


def live_sites_among(tracked: dict[int, sqlite3.Connection]) -> dict[int, str]:
    """Open-site attribution for those of ``tracked`` still executing, by id.

    Reads each entry's own object, so identity comes from the ledger's strong
    reference, never an id matched against unrelated gc objects.
    """
    if not tracked:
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


def close_app_factory_connections() -> None:
    """Close every open connection the app factory left, forgetting each entry.

    A tracked connection already closed is forgotten too: a stale entry
    outlives its object and would keep the sweep's input dishonest.
    """
    with _LEDGER_LOCK:
        for cid, conn in list(_SESSION_LEDGER.items()):
            if _OWNERS.get(cid, _NO_OWNER) != _APP_FACTORY_OWNER:
                continue
            if still_executing(conn):
                conn.close()
            _SESSION_LEDGER.pop(cid, None)
            _SITES.pop(cid, None)
            _OWNERS.pop(cid, None)


__all__ = ["close_app_factory_connections", "live_ledgered_sites", "live_sites_among"]
