"""Which threads hold an open read door on each store connection.

The read-only flag is connection-global while a door is thread-local, so only a
per-connection holder record can tell a concurrent reader from a real leak.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable

from crawlutron.runtime import process_state

# A connection's row holds the idents of the doors open on it. Idents are read at
# entry and dropped at exit, so a generator finalized by another thread still frees it.
_READ_DOORS: dict[sqlite3.Connection, set[int]] = {}
# Reentrant: a reset probes the holders (which prunes) inside one critical section.
_READ_DOORS_LOCK = threading.RLock()


def _live_idents() -> set[int]:
    """Idents of threads that still exist: an ident can be recycled after its thread dies."""
    return {thread.ident for thread in threading.enumerate() if thread.ident is not None}


def enter(conn: sqlite3.Connection, ident: int, flip: Callable[[int], None]) -> None:
    """Record a holder; only the first turns the shared flag on, inside the same lock."""
    with _READ_DOORS_LOCK:
        holders = _READ_DOORS.setdefault(conn, set())
        holders.add(ident)
        if len(holders) > 1:
            return
        try:
            flip(1)
        except BaseException:
            holders.discard(ident)
            del _READ_DOORS[conn]
            raise


def leave(conn: sqlite3.Connection, ident: int, flip: Callable[[int], None]) -> None:
    """Drop one holder's hold; only the last turns the shared flag off, inside the lock."""
    with _READ_DOORS_LOCK:
        holders = _READ_DOORS.get(conn)
        if holders is None:
            return
        holders.discard(ident)
        if holders:
            return
        del _READ_DOORS[conn]
        flip(0)


def live_holders(conn: sqlite3.Connection) -> list[int]:
    """Live threads holding a door on this connection, for a refusal to name.

    Never prunes: the row is the only record that authorizes clearing the flag, so a
    diagnostic must leave it for the door's own exit to delete.
    """
    with _READ_DOORS_LOCK:
        holders = _READ_DOORS.get(conn)
        if holders is None:
            return []
        return sorted(holders & _live_idents())


def lock_held_elsewhere() -> bool:
    """Whether another thread holds the registry lock right now, without waiting for it."""
    acquired = _READ_DOORS_LOCK.acquire(blocking=False)
    if acquired:
        _READ_DOORS_LOCK.release()
    return not acquired


def _reset() -> None:
    """Drop door rows for test isolation; a live holder's row survives with its flag."""
    with _READ_DOORS_LOCK:
        live = _live_idents()
        held = {conn for conn, holders in _READ_DOORS.items() if holders & live}
        if not held:
            _READ_DOORS.clear()
            return
        for conn in [conn for conn in _READ_DOORS if conn not in held]:
            del _READ_DOORS[conn]


def _has() -> bool:
    """Whether any connection still carries a door row."""
    return bool(_READ_DOORS)


process_state.register(__name__, _reset, _has)
