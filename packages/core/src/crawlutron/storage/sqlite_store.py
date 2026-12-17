"""SQLite connection configuration and schema-introspection chokepoints."""

from __future__ import annotations

import secrets
import sqlite3
import threading
import time
import weakref
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from crawlutron.storage.migrations.manifest import StoreSchema

from crawlutron.runtime import process_state

_BUSY_TIMEOUT_MS = 5000

# `journal_mode=WAL` writes the header, so concurrent startups converting one fresh
# file get SQLITE_BUSY that busy_timeout never sees; a bounded retry covers the wait.
_WAL_RETRY_SECONDS = 15.0
_WAL_RETRY_BACKOFF_SECONDS = 0.05

#: The two bounds become ``configure_store_connection`` keyword arguments; the
#: module constants only hold the shipped defaults.


@dataclass(frozen=True)
class ColumnInfo:
    _cid: int
    name: str
    sqlite_type: str
    not_null: int
    default: object
    primary_key_position: int


@dataclass(frozen=True)
class IndexInfo:
    name: str
    unique: int
    columns: tuple[str, ...]
    origin: str
    where: str | None


def _set_busy_timeout(conn: sqlite3.Connection, milliseconds: int) -> None:
    """Set ``PRAGMA busy_timeout`` through the one chokepoint that splices a value in,
    through the same allowlist as every spliced fragment. A busy timeout is a
    non-negative millisecond integer; a negative/float/signed/dotted value is what SQLite misreads.
    """
    conn.execute(f"PRAGMA busy_timeout={_validated_identifier(str(milliseconds))}")


def configure_store_connection(
    conn: sqlite3.Connection,
    *,
    busy_timeout_ms: int = _BUSY_TIMEOUT_MS,
    wal_retry_seconds: float = _WAL_RETRY_SECONDS,
) -> sqlite3.Connection:
    """Apply every connection-scoped service SQLite PRAGMA in this one function.

    ``busy_timeout_ms`` and ``wal_retry_seconds`` bound the WAL-conversion
    retry a caller tunes for a contended or already-configured store."""
    # `synchronous` stays at SQLite's FULL default: under 0.05ms/commit
    # here, so the fsync tax is immaterial (measured directly against this store).
    _set_busy_timeout(conn, busy_timeout_ms)
    _ensure_wal(conn, busy_timeout_ms=busy_timeout_ms, wal_retry_seconds=wal_retry_seconds)
    conn.isolation_level = None
    if conn.isolation_level is not None:
        raise RuntimeError("store connection must run in autocommit mode")
    return conn


def _ensure_wal(
    conn: sqlite3.Connection,
    *,
    busy_timeout_ms: int,
    wal_retry_seconds: float,
) -> None:
    """Bound WAL setup to the caller's total wal_retry_seconds on every platform.

    Each attempt caps busy_timeout at the remaining time; a progress handler aborts
    any conversion past the deadline. The handler is cleared on exit; busy_timeout is restored.
    """
    deadline = time.monotonic() + wal_retry_seconds
    try:
        while True:
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                raise sqlite3.OperationalError("database is locked")
            _set_busy_timeout(conn, max(1, min(busy_timeout_ms, remaining_ms)))
            conn.set_progress_handler(lambda: 1 if time.monotonic() >= deadline else 0, 1000)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                return
            except sqlite3.OperationalError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(min(_WAL_RETRY_BACKOFF_SECONDS, max(0, remaining_ms / 1000.0)))
    finally:
        conn.set_progress_handler(None, 0)
        _set_busy_timeout(conn, busy_timeout_ms)


class _StoreConnection(sqlite3.Connection):
    """Store connection: drops its transaction-state attribute on close."""

    _crawlutron_store_connection = True

    def close(self) -> None:
        super().close()
        self.__dict__.pop("_crawlutron_txn_state", None)


def _open_raw_store_connection(
    db_path: str | Path,
) -> tuple[sqlite3.Connection, str | None]:
    if str(db_path) == ":memory:":
        memory_name = f"crawlutron-{secrets.token_hex(16)}"
        conn = sqlite3.connect(
            f"file:{memory_name}?mode=memory&cache=shared",
            check_same_thread=False,
            uri=True,
            factory=_StoreConnection,
        )
        return conn, memory_name
    return sqlite3.connect(str(db_path), check_same_thread=False, factory=_StoreConnection), None


class _ProcessLock:
    """Reentrant per-db lock tracking active contexts and store-owner tokens."""

    __slots__ = ("_active", "_key", "_lock", "_tokens", "__weakref__")

    def __init__(self, key: str) -> None:
        self._key = key
        self._lock = threading.RLock()
        self._tokens: set[object] = set()
        self._active = 0

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        """Acquire the underlying reentrant lock while tracking active holders."""
        with _PROCESS_LOCKS_GUARD:
            self._active += 1
            if _PROCESS_LOCKS.get(self._key) is None:
                _PROCESS_LOCKS[self._key] = self
        acquired = self._lock.acquire(blocking=blocking, timeout=timeout)
        if not acquired:
            with _PROCESS_LOCKS_GUARD:
                self._active -= 1
                _drop_if_unused(self)
        return acquired

    def release(self) -> None:
        """Release the underlying lock once; a failed release leaves active unchanged."""
        self._lock.release()
        with _PROCESS_LOCKS_GUARD:
            self._active -= 1
            _drop_if_unused(self)

    def __enter__(self) -> _ProcessLock:
        self.acquire()
        return self

    def __exit__(self, _exc_type: object, _exc: object, _traceback: object) -> None:
        self.release()


_PROCESS_LOCKS: dict[str, _ProcessLock] = {}
_LIVE_LOCKS: weakref.WeakValueDictionary[str, _ProcessLock] = weakref.WeakValueDictionary()
_PROCESS_LOCKS_GUARD = threading.Lock()


def _drop_if_unused(entry: _ProcessLock) -> None:
    """Remove a lock from the strong map once no token or active context pins it."""
    if not entry._tokens and entry._active == 0 and _PROCESS_LOCKS.get(entry._key) is entry:
        _PROCESS_LOCKS.pop(entry._key, None)


def store_lock_key(db_path: str | Path, memory_name: str | None = None) -> str:
    """One lock key per database, however the caller spelled the path.
    The migration backend opens the *resolved* file, so a raw-path key would name
    a different lock (symlink is the ordinary case); two keys means no exclusion.
    """
    if memory_name is not None:
        return f"memory:{memory_name}"
    return str(Path(db_path).resolve())


def process_lock(key: str, *, token: object | None = None) -> threading.RLock:
    """The one lock every writer, migration, and store on this database takes.

    A store passes its own ``token``; releasing it drops the map entry only after
    every token and active context is gone, and handed-out entries stay identical.
    """
    with _PROCESS_LOCKS_GUARD:
        entry = _LIVE_LOCKS.get(key)
        if entry is None:
            entry = _ProcessLock(key)
            _LIVE_LOCKS[key] = entry
        if token is not None:
            entry._tokens.add(token)
            _PROCESS_LOCKS[key] = entry
        return cast(threading.RLock, entry)


def _release_process_lock(key: str, token: object) -> None:
    """Release one store token; a repeated release is a no-op."""
    with _PROCESS_LOCKS_GUARD:
        entry = _PROCESS_LOCKS.get(key)
        if entry is None or token not in entry._tokens:
            return
        entry._tokens.discard(token)
        _drop_if_unused(entry)


def _reset() -> None:
    """Drop the per-process file locks (test isolation)."""
    with _PROCESS_LOCKS_GUARD:
        _PROCESS_LOCKS.clear()
        _LIVE_LOCKS.clear()


def _has() -> bool:
    """Whether any process-wide lock is cached right now."""
    with _PROCESS_LOCKS_GUARD:
        return bool(_PROCESS_LOCKS)


process_state.register(__name__, _reset, _has)


def connect_store(
    db_path: str | Path,
    *,
    schema: StoreSchema,
    companions: Sequence[StoreSchema] = (),
) -> tuple[sqlite3.Connection, str | None]:
    """Open and configure the long-lived store connection, then migrate its database.

    ``companions`` are the other schemas this one file carries, so counting a companion
    table inside a write transaction owns both; the memory name is returned for locking.
    """
    # Service PRAGMAs come from ``configure_store_connection``; the migration's own
    # connection carries the same PRAGMAs, which is why writes serialize on the file's lock.
    conn, memory_name = _open_raw_store_connection(db_path)
    try:
        configure_store_connection(conn)
        from crawlutron.storage.migrations import migrate_store

        for owned in (schema, *companions):
            migrate_store(db_path, owned, memory_name=memory_name)
    except BaseException:
        conn.close()
        raise
    return conn, memory_name


def _close_store_connection(
    conn: sqlite3.Connection,
    lock_key: str | None,
    door: Callable[[sqlite3.Connection], None] | None,
    lock_token: object | None,
) -> None:
    """Close a store connection and release its process-lock token natively."""
    try:
        if door is None:
            conn.close()
        else:
            door(conn)
    finally:
        if lock_key is not None and lock_token is not None:
            _release_process_lock(lock_key, lock_token)


class _ConnLifecycle:
    """The GC finalizer plus the explicit close door that bypasses the GC flush."""

    __slots__ = ("_conn", "_finalizer", "_lock_key", "_lock_token")

    def __init__(
        self,
        store: object,
        conn: sqlite3.Connection,
        lock_key: str | None,
        lock_token: object | None,
        door: Callable[[sqlite3.Connection], None] | None,
    ) -> None:
        self._conn = conn
        self._lock_key = lock_key
        self._lock_token = lock_token
        self._finalizer = weakref.finalize(store, _close_store_connection, conn, lock_key, door, lock_token)

    @property
    def alive(self) -> bool:
        """Whether the GC finalizer is still armed."""
        return self._finalizer.alive

    def detach(self) -> None:
        """Cancel the GC finalizer (an explicit close owns the connection now)."""
        self._finalizer.detach()

    def close_explicit(self) -> None:
        """Close without the GC-only flush door, then release the token once."""
        self._finalizer.detach()
        _close_store_connection(self._conn, self._lock_key, None, self._lock_token)


def bind_conn_lifecycle(
    store: object,
    *,
    door: Callable[[sqlite3.Connection], None] | None = None,
    lock_key: str | None = None,
    lock_token: object | None = None,
) -> _ConnLifecycle | None:
    """Bind the GC-time close and explicit close doors for one store connection."""
    conn = getattr(store, "_conn", None)
    if conn is None:
        return None
    return _ConnLifecycle(store, conn, lock_key, lock_token, door)


def _validated_identifier(value: str) -> str:
    if not value.replace("_", "").isalnum():
        raise ValueError(f"unsafe SQL identifier: {value!r}")
    return value


def table_columns(conn: sqlite3.Connection, table: str) -> tuple[ColumnInfo, ...]:
    """Return SQLite's ordered column metadata for ``table``."""
    table = _validated_identifier(table)
    return tuple(ColumnInfo(*row) for row in conn.execute(f"PRAGMA table_info({table})"))


def table_has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """Whether ``table`` already has ``column``."""
    return any(info.name == column for info in table_columns(conn, table))


def connection_data_version(conn: sqlite3.Connection) -> int:
    """``PRAGMA data_version``: how many foreign commits this connection has seen.

    The one PRAGMA read outside ``configure_store_connection``'s write path, so
    the chokepoint gate keeps every PRAGMA text in this module."""
    return int(conn.execute("PRAGMA data_version").fetchone()[0])


def table_indexes(conn: sqlite3.Connection, table: str) -> tuple[IndexInfo, ...]:
    """Return explicit and SQLite-generated index metadata for ``table``."""
    table = _validated_identifier(table)
    indexes: list[IndexInfo] = []
    for row in conn.execute(f"PRAGMA index_list({table})"):
        index_name = _validated_identifier(str(row[1]))
        columns = tuple(str(index_row[2]) for index_row in conn.execute(f"PRAGMA index_info({index_name})"))
        indexes.append(
            IndexInfo(
                name=index_name,
                unique=int(row[2]),
                columns=columns,
                origin=str(row[3]),
                where=None if not row[4] else str(row[4]),
            )
        )
    return tuple(indexes)


__all__ = [
    "ColumnInfo",
    "IndexInfo",
    "bind_conn_lifecycle",
    "configure_store_connection",
    "connect_store",
    "connection_data_version",
    "process_lock",
    "store_lock_key",
    "table_columns",
    "table_has_column",
    "table_indexes",
]
