"""Per-connection transaction state storage: object-attached when possible."""

from __future__ import annotations

import sqlite3
import threading
import weakref
from dataclasses import dataclass, field

from crawlutron.runtime import process_state

_STATE_ATTRIBUTE = "_crawlutron_txn_state"
_CONN_STATE: dict[sqlite3.Connection, TxnState] = {}
_ATTACHED_STATES: weakref.WeakSet[sqlite3.Connection] = weakref.WeakSet()
_CONN_STATE_LOCK = threading.Lock()


@dataclass
class TxnState:
    active: bool = False
    owner: str = ""
    statements: set[str] = field(default_factory=set)
    rows_written: int = 0
    size_written: int = 0
    poisoned: bool = False


def state_for(conn: sqlite3.Connection) -> TxnState:
    with _CONN_STATE_LOCK:
        state = getattr(conn, _STATE_ATTRIBUTE, None)
        if state is None:
            state = _CONN_STATE.get(conn)
        if state is None:
            state = TxnState()
            try:
                setattr(conn, _STATE_ATTRIBUTE, state)
            except AttributeError:
                _CONN_STATE[conn] = state
            else:
                try:
                    _ATTACHED_STATES.add(conn)
                except TypeError:
                    _CONN_STATE[conn] = state
        return state


def held_state(conn: sqlite3.Connection) -> TxnState | None:
    """The state already recorded for this connection, never a new row."""
    with _CONN_STATE_LOCK:
        state = getattr(conn, _STATE_ATTRIBUTE, None)
        return state if state is not None else _CONN_STATE.get(conn)


def drop_state(conn: sqlite3.Connection) -> None:
    with _CONN_STATE_LOCK:
        if getattr(conn, _STATE_ATTRIBUTE, None) is not None:
            try:
                delattr(conn, _STATE_ATTRIBUTE)
            except AttributeError:
                pass
        try:
            _ATTACHED_STATES.discard(conn)
        except TypeError:
            pass
        _CONN_STATE.pop(conn, None)


def reset_state() -> None:
    """Drop every stored transaction state (test isolation)."""
    with _CONN_STATE_LOCK:
        _CONN_STATE.clear()
        for conn in list(_ATTACHED_STATES):
            if getattr(conn, _STATE_ATTRIBUTE, None) is not None:
                try:
                    delattr(conn, _STATE_ATTRIBUTE)
                except AttributeError:
                    pass
        _ATTACHED_STATES.clear()


def has_state() -> bool:
    """Whether any transaction state is held right now."""
    with _CONN_STATE_LOCK:
        if _CONN_STATE:
            return True
        return any(getattr(conn, _STATE_ATTRIBUTE, None) is not None for conn in list(_ATTACHED_STATES))


process_state.register(__name__, reset_state, has_state)
