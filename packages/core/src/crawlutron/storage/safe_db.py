"""Safe read/write/update/destroy primitives on one shared SQLite connection."""

from __future__ import annotations

import asyncio
import math
import sqlite3
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import cast

from crawlutron.runtime import process_state
from crawlutron.storage import read_door_registry


class StorageError(Exception):
    """Base for every storage write-door error."""


class StorageBusy(StorageError):
    """BEGIN IMMEDIATE failed after the busy timeout; no silent retry."""


class StoreClosed(StorageError):
    """The store's connection is closed."""


class StoreConnectionPoisoned(StorageError):
    """COMMIT or ROLLBACK failed; the connection is fail-closed."""


class WriteRejected(StorageError):
    """A write was refused: loop thread, duplicate statement, or size cap."""


class RowWriteRefused(WriteRejected):
    """A job row's tombstone or generation fence refused the write."""

    tombstoned: bool = False


class ReadRejected(StorageError):
    """A read was refused: loop thread, row cap, size cap, deadline, or data_version mismatch."""


_WRITE_TXN = threading.local()
_READ_TXN = threading.local()


def _exec(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> sqlite3.Cursor:
    """Execute one statement, translating a closed-connection error into StoreClosed."""
    try:
        return conn.execute(sql, params)
    except sqlite3.ProgrammingError as exc:
        raise StoreClosed(str(exc)) from exc


@contextmanager
def _transaction(
    conn: sqlite3.Connection,
    begin_sql: str,
    *,
    state: _TxnState | None,
) -> Generator[None]:
    """BEGIN ``begin_sql``, yield, roll back on failure, commit on success.

    ``state`` is marked poisoned when commit or rollback itself fails.
    """
    try:
        _exec(conn, begin_sql)
    except sqlite3.OperationalError as exc:
        raise StorageBusy(str(exc)) from exc
    try:
        yield
    except BaseException:
        try:
            _exec(conn, "ROLLBACK")
        except sqlite3.Error as exc:
            if state is not None:
                state.poisoned = True
            raise StoreConnectionPoisoned(str(exc)) from exc
        raise
    try:
        _exec(conn, "COMMIT")
    except sqlite3.Error as exc:
        if state is not None:
            state.poisoned = True
        raise StoreConnectionPoisoned(str(exc)) from exc


def _off_loop() -> None:
    """Raise when the current thread runs a running event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if getattr(_WRITE_TXN, "allow_depth", 0) == 0:
        raise WriteRejected(f"storage write on the event-loop thread ({loop!r}); use a store worker")


def assert_off_main_thread() -> None:
    """Raise ReadRejected when the current thread runs a running event loop without read allowance."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if getattr(_READ_TXN, "allow_depth", 0) == 0:
        raise ReadRejected(f"storage read on the event-loop thread ({loop!r}); use a store worker")


@contextmanager
def allow_on_loop() -> Generator[None]:
    """Temporarily permit loop-thread writes (lifespan bootstrap, shutdown sweeps)."""
    _WRITE_TXN.allow_depth = getattr(_WRITE_TXN, "allow_depth", 0) + 1
    try:
        yield
    finally:
        _WRITE_TXN.allow_depth = getattr(_WRITE_TXN, "allow_depth", 0) - 1


@contextmanager
def allow_on_loop_read() -> Generator[None]:
    """Temporarily permit loop-thread reads (bootstrap, shutdown sweeps)."""
    _READ_TXN.allow_depth = getattr(_READ_TXN, "allow_depth", 0) + 1
    try:
        yield
    finally:
        _READ_TXN.allow_depth = getattr(_READ_TXN, "allow_depth", 0) - 1


@dataclass
class _TxnState:
    active: bool = False
    owner: str = ""
    statements: set[str] = field(default_factory=set)
    rows_written: int = 0
    size_written: int = 0
    poisoned: bool = False


_CONN_STATE: dict[sqlite3.Connection, _TxnState] = {}
_CONN_STATE_LOCK = threading.Lock()


def _state_for(conn: sqlite3.Connection) -> _TxnState:
    with _CONN_STATE_LOCK:
        state = _CONN_STATE.get(conn)
        if state is None:
            state = _CONN_STATE[conn] = _TxnState()
        return state


def _held_state(conn: sqlite3.Connection) -> _TxnState | None:
    """The state already recorded for this connection, never a new row."""
    with _CONN_STATE_LOCK:
        return _CONN_STATE.get(conn)


def _drop_state(conn: sqlite3.Connection) -> None:
    with _CONN_STATE_LOCK:
        _CONN_STATE.pop(conn, None)


def forget_connection_state(conn: sqlite3.Connection) -> None:
    """Drop the stored transaction state for a connection that is now closed."""
    _drop_state(conn)


@contextmanager
def txn_write(conn: sqlite3.Connection, *, owner: str = "") -> Generator[None]:
    """BEGIN IMMEDIATE, commit, roll back on failure; one write txn per thread."""
    _off_loop()
    # Every refusal below happens before a row exists: a row created for a write
    # that never opened would pin the connection in the registry until restart.
    current = _held_state(conn)
    if current is not None and current.poisoned:
        raise StoreConnectionPoisoned(f"connection {conn!r} is poisoned; fail-closed")
    if current is not None and current.active:
        raise WriteRejected(f"nested write transaction on {conn!r}; already open by {current.owner}")
    depth = getattr(_WRITE_TXN, "depth", 0)
    if depth > 0:
        raise WriteRejected("second concurrent write transaction on this thread")
    # A leaked read-only flag is fail-closed: refuse the write rather than clear
    # it, so a write can never defeat a read door that still holds the connection.
    flag = cast(tuple[int], _exec(conn, "PRAGMA query_only").fetchone())
    if flag[0] != 0:
        holders = read_door_registry.live_holders(conn)
        if holders:
            raise WriteRejected(
                f"connection {conn!r} is read-only; query_only held by a read door on thread(s) {holders}"
            )
        raise WriteRejected(f"connection {conn!r} is read-only; PRAGMA query_only leaked on")
    state = _state_for(conn)
    state.active = True
    state.owner = owner
    state.statements = set()
    state.rows_written = 0
    state.size_written = 0
    state.poisoned = False
    _WRITE_TXN.depth = depth + 1
    try:
        with _transaction(conn, "BEGIN IMMEDIATE", state=state):
            yield
    finally:
        _WRITE_TXN.depth = depth
        state.active = False
        state.owner = ""
        if not state.poisoned:
            _drop_state(conn)


@contextmanager
def in_txn(conn: sqlite3.Connection) -> Generator[None]:
    """Assert an active transaction; run statements without opening one."""
    state = _held_state(conn)
    if not conn.in_transaction:
        raise WriteRejected("in_txn used outside an active transaction")
    if state is None or not state.active:
        raise WriteRejected("in_txn used outside a write transaction")
    yield


def _row_byte_width(row) -> int:
    """Bytes a row actually carries: None is zero, blobs their length,
    text its utf-8 width, other scalars their utf-8 rendering."""
    total = 0
    for v in row:
        if v is None:
            continue
        if isinstance(v, (bytes, bytearray, memoryview)):
            total += len(v)
        elif isinstance(v, str):
            total += len(v.encode("utf-8"))
        else:
            total += len(str(v).encode("utf-8"))
    return total


def _apply_bounds(row, owner: str) -> None:
    """Accrue one row into every active bound and enforce each cap."""
    for ctx in getattr(_READ_TXN, "bound_stack", ()):
        ctx["rows"] += 1
        if ctx["max_rows"] is not None and ctx["rows"] > ctx["max_rows"]:
            raise ReadRejected(f"read row cap exceeded: {ctx['rows']} > {ctx['max_rows']}")
        ctx["bytes"] += _row_byte_width(row)
        if ctx["max_bytes"] is not None and ctx["bytes"] > ctx["max_bytes"]:
            raise ReadRejected(f"read size cap exceeded: {ctx['bytes']} > {ctx['max_bytes']}")
        if ctx["deadline"] is not None and time.monotonic() > ctx["deadline"]:
            raise ReadRejected(f"read deadline exceeded for {owner!r}")


def _bound_stack() -> list[dict[str, int | float | None]]:
    """This thread's bound stack, created on first use."""
    stack = cast(list[dict[str, int | float | None]] | None, getattr(_READ_TXN, "bound_stack", None))
    if stack is None:
        stack = []
        _READ_TXN.bound_stack = stack
    return stack


def _push_bound(context: dict[str, int | float | None]) -> None:
    """Add one bound to this thread's stack, creating the stack on first use."""
    _bound_stack().append(context)


def _drop_bound(context: dict[str, int | float | None]) -> None:
    """Remove this call's own bound by identity, and the empty stack with it."""
    remaining = [entry for entry in _bound_stack() if entry is not context]
    if remaining:
        _READ_TXN.bound_stack = remaining
    else:
        del _READ_TXN.bound_stack


@contextmanager
def txn_read(
    conn: sqlite3.Connection,
    *,
    max_rows: int | None = None,
    max_bytes: int | None = None,
    deadline: float | None = None,
    owner: str = "",
) -> Generator[None]:
    """BEGIN DEFERRED for consistent reads.
    Reentrant: a nested call joins the outer snapshot; depth restored on every path.
    Bounds stack: the tightest active cap/deadline wins."""
    assert_off_main_thread()
    # A read opens no write txn, so it must not register a row: only an existing
    # write row can be poisoned, and a row created here would never be dropped.
    state = _held_state(conn)
    if state is not None and state.poisoned:
        raise StoreConnectionPoisoned(f"connection {conn!r} is poisoned; fail-closed")
    depth = getattr(_READ_TXN, "depth", 0)
    outer_conn = getattr(_READ_TXN, "conn", None)
    if deadline is not None and time.monotonic() > deadline:
        raise ReadRejected(f"read deadline exceeded for {owner!r}")
    # Every refusal below this line happens before anything is pushed, so a
    # refused read leaves the thread-local bounds exactly as it found them.
    if depth > 0 and outer_conn is not conn:
        raise ReadRejected("second concurrent read transaction on this thread")
    context = None
    if max_rows is not None or max_bytes is not None or deadline is not None:
        context = {"rows": 0, "bytes": 0, "max_rows": max_rows, "max_bytes": max_bytes, "deadline": deadline}
    try:
        if context is not None:
            _push_bound(context)
        if depth > 0:
            _READ_TXN.depth = depth + 1
            try:
                yield
            finally:
                _READ_TXN.depth = depth
            return
        with _read_fresh(conn, owner, context):
            yield
    finally:
        if context is not None:
            _drop_bound(context)


@contextmanager
def _read_only(conn: sqlite3.Connection) -> Generator[None]:
    """Refuse writes on this connection for one read transaction.

    The flag is connection-global; the holder record is what tells a concurrent
    reader on another thread apart from a genuine leak.
    """
    holder = threading.get_ident()

    def flip(value: int) -> None:
        _exec(conn, f"PRAGMA query_only={'ON' if value else 'OFF'}")

    # The registry owns the flag transition: flipping outside its lock let an exit's OFF
    # land after a new door's ON, leaving a live holder on a connection writes accept.
    read_door_registry.enter(conn, holder, flip)
    try:
        yield
    finally:
        read_door_registry.leave(conn, holder, flip)


@contextmanager
def _read_fresh(
    conn: sqlite3.Connection,
    owner: str,
    context: dict | None,
) -> Generator[None]:
    """Run one fresh read transaction (depth == 0): counting row factory + txn."""
    _READ_TXN.depth = 1
    _READ_TXN.conn = conn

    original_row_factory = conn.row_factory

    def counting_row_factory(_cursor, row):
        _apply_bounds(row, owner)
        if original_row_factory is not None:
            return original_row_factory(_cursor, row)
        return row

    if context is not None:
        conn.row_factory = counting_row_factory
    try:
        with _read_only(conn), _transaction(conn, "BEGIN DEFERRED", state=None):
            yield
    finally:
        if context is not None:
            conn.row_factory = original_row_factory
        _READ_TXN.depth = 0
        _READ_TXN.conn = None


def read_data_version(conn: sqlite3.Connection) -> int:
    """Capture PRAGMA data_version for optimistic read-then-write consistency."""
    row = _exec(conn, "PRAGMA data_version").fetchone()
    return int(row[0])


def read_txn_depth() -> int:
    """Current read-transaction nesting depth on this thread (public door for tests)."""
    return getattr(_READ_TXN, "depth", 0)


def read_closed_as[T](read: Callable[[], T], closed: T) -> T:
    """Run one probe read, answering ``closed`` when the store is already closed.

    A teardown probe runs after the test that closed the store, so a closed
    connection must read as empty instead of raising out of the reset sweep.
    """
    try:
        return read()
    except StoreClosed:
        return closed


class _StoredNumberRefused(ValueError):
    """A stored scalar that is not the number its column declares."""


def stored_number[Number: (int, float)](
    value: object, column: str, kind: Callable[[int | float | str], Number]
) -> Number:
    """One untyped SQLite scalar as its column's number, or a refusal naming the column.

    A bool, a blob, padded text and a non-finite number are all refused: SQLite returns
    whatever a writer stored, and each of those poisons a comparison instead of failing.
    """
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise _StoredNumberRefused(f"{column} is not a stored number: {value!r}")
    if isinstance(value, str) and value != value.strip():
        raise _StoredNumberRefused(f"{column} is not a stored number: padded text {value!r}")
    try:
        number = kind(value)
    except (TypeError, ValueError, OverflowError):
        raise _StoredNumberRefused(f"{column} is not a stored number: {value!r}") from None
    try:
        finite = math.isfinite(number)
    except OverflowError:
        # An integer past float range has no finite float reading: refused, not crashed.
        finite = False
    if not finite:
        raise _StoredNumberRefused(f"{column} is not a finite number: {value!r}")
    return number


def assert_data_version_stable(conn: sqlite3.Connection, before: int) -> None:
    """Raise ReadRejected if data_version changed since `before` was captured."""
    after = read_data_version(conn)
    if after != before:
        raise ReadRejected(f"data_version changed from {before} to {after}; concurrent write detected")


def wal_checkpoint(conn: sqlite3.Connection) -> tuple[int, int, int]:
    """Truncate the WAL; refuse a busy or incomplete checkpoint with its PRAGMA columns."""
    row = _exec(conn, "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if row is None or len(row) < 3:
        raise StorageBusy(f"wal_checkpoint returned no verdict row: {row!r}")
    busy, log_frames, checkpointed = (int(row[0]), int(row[1]), int(row[2]))
    if busy != 0 or checkpointed != log_frames:
        raise StorageBusy(
            f"wal_checkpoint incomplete: busy={busy}, log={log_frames}, checkpointed={checkpointed}"
        )
    return (busy, log_frames, checkpointed)


def _reset() -> None:
    """Drop every stored transaction state (test isolation).

    Door rows belong to ``read_door_registry``, which is registered on its own so a
    live holder's row survives a reset instead of stranding the flag unclaimed.
    """
    with _CONN_STATE_LOCK:
        _CONN_STATE.clear()


def _has() -> bool:
    """Whether any transaction state is held right now."""
    return bool(_CONN_STATE)


process_state.register(__name__, _reset, _has)


__all__ = [
    "ReadRejected",
    "RowWriteRefused",
    "StorageBusy",
    "StorageError",
    "StoreClosed",
    "StoreConnectionPoisoned",
    "WriteRejected",
    "allow_on_loop",
    "allow_on_loop_read",
    "assert_data_version_stable",
    "assert_off_main_thread",
    "forget_connection_state",
    "in_txn",
    "read_closed_as",
    "read_data_version",
    "read_txn_depth",
    "stored_number",
    "txn_read",
    "txn_write",
    "wal_checkpoint",
]
