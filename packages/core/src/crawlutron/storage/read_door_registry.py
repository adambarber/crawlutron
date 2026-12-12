"""Which threads hold an open read door on each store connection.

The read-only flag is connection-global while a door is thread-local, so only a
per-connection holder record can tell a concurrent reader from a real leak.
"""

from __future__ import annotations

import sqlite3
import threading

from crawlutron.runtime import process_state

# A connection's row holds the idents of the doors open on it. Idents are read at
# entry and dropped at exit, so a generator finalized by another thread still frees it.
_READ_DOORS: dict[sqlite3.Connection, set[int]] = {}
# Reentrant: a reset probes the holders (which prunes) inside one critical section.
_READ_DOORS_LOCK = threading.RLock()


def _live_idents() -> set[int]:
    """Idents of threads that still exist: an ident can be recycled after its thread dies."""
    return {thread.ident for thread in threading.enumerate() if thread.ident is not None}


def enter(conn: sqlite3.Connection, ident: int) -> bool:
    """Record a holder; True only for the first, the one that turns the flag on."""
    with _READ_DOORS_LOCK:
        holders = _READ_DOORS.setdefault(conn, set())
        first = not holders
        holders.add(ident)
        return first


def leave(conn: sqlite3.Connection, ident: int) -> bool:
    """Drop one holder's hold; True only for the last, the one that clears the flag."""
    with _READ_DOORS_LOCK:
        holders = _READ_DOORS.get(conn)
        if holders is None:
            return False
        holders.discard(ident)
        if holders:
            return False
        del _READ_DOORS[conn]
        return True


def live_holders(conn: sqlite3.Connection) -> list[int]:
    """Live threads holding a door on this connection; dead holders are pruned."""
    with _READ_DOORS_LOCK:
        holders = _READ_DOORS.get(conn)
        if holders is None:
            return []
        holders &= _live_idents()
        if not holders:
            del _READ_DOORS[conn]
            return []
        return sorted(holders)


def _reset() -> None:
    """Drop door rows for test isolation; a live holder's row survives with its flag."""
    with _READ_DOORS_LOCK:
        if not any(holders & _live_idents() for holders in _READ_DOORS.values()):
            _READ_DOORS.clear()
            return
        for conn in list(_READ_DOORS):
            live_holders(conn)


def _has() -> bool:
    """Whether any connection still carries a door row."""
    return bool(_READ_DOORS)


process_state.register(__name__, _reset, _has)
