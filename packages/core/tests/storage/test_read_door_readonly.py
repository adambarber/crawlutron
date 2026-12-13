"""The read door refuses every write that a read transaction could smuggle.

Pins the read-only boundary itself: a write attempted through `txn_read` never
reaches the database, and the flag enforcing it never outlives the door.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager

import pytest

from crawlutron.runtime import process_state
from crawlutron.storage import read_door_registry, safe_db
from crawlutron.storage.safe_db import StorageBusy, WriteRejected, txn_read, txn_write

_REFUSED = (
    "INSERT INTO t (k, v) VALUES (2, 1)",
    "UPDATE t SET v = 0 WHERE k = 1",
    "DELETE FROM t WHERE k = 1",
    "CREATE TABLE extra (a INTEGER)",
    "CREATE TEMP TABLE scratch (a INTEGER)",
    "DROP TABLE t",
)


def _seeded(tmp_path) -> sqlite3.Connection:
    """One committed row, so a refused write has a value to leave unchanged."""
    conn = sqlite3.connect(str(tmp_path / "read_door.db"), isolation_level=None)
    conn.execute("CREATE TABLE t (k INTEGER PRIMARY KEY, v INTEGER)")
    with txn_write(conn):
        conn.execute("INSERT INTO t (k, v) VALUES (1, 7)")
    return conn


def _shared_seeded(tmp_path, name: str = "shared.db") -> sqlite3.Connection:
    """A seeded connection admitted on every thread, as the store's connections are."""
    conn = sqlite3.connect(str(tmp_path / name), isolation_level=None, check_same_thread=False)
    conn.execute("CREATE TABLE t (k INTEGER PRIMARY KEY, v INTEGER)")
    with txn_write(conn):
        conn.execute("INSERT INTO t (k, v) VALUES (1, 7)")
    return conn


@contextmanager
def _read_door_held_on_another_thread(conn: sqlite3.Connection) -> Generator[int, None, None]:
    """Open a read door on a worker thread, yielding its ident until the block ends."""
    entered, release = threading.Event(), threading.Event()
    errors: list[BaseException] = []

    def hold() -> None:
        try:
            with txn_read(conn):
                entered.set()
                release.wait(5.0)
        except BaseException as exc:
            errors.append(exc)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    try:
        assert entered.wait(5.0), "the read door never opened on the worker thread"
        ident = holder.ident
        assert ident is not None, "a started thread has an ident"
        yield ident
    finally:
        release.set()
        holder.join(5.0)
    assert not holder.is_alive(), "the read door thread never exited"
    assert not errors, errors


@pytest.mark.parametrize("statement", _REFUSED)
def test_a_write_inside_the_read_door_is_refused(tmp_path, statement: str) -> None:
    """Every write shape fails, and the row it targeted is untouched."""
    conn = _seeded(tmp_path)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            with txn_read(conn):
                conn.execute(statement)
        assert conn.execute("SELECT v FROM t WHERE k = 1").fetchone() == (7,)
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone() == (1,)
    finally:
        conn.close()


def test_a_write_after_a_completed_read_succeeds(tmp_path) -> None:
    """The door itself clears the flag: the next write is unaffected."""
    conn = _seeded(tmp_path)
    try:
        with txn_read(conn):
            assert conn.execute("SELECT v FROM t WHERE k = 1").fetchone() == (7,)
        assert conn.execute("PRAGMA query_only").fetchone() == (0,)
        with txn_write(conn):
            conn.execute("INSERT INTO t (k, v) VALUES (2, 8)")
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone() == (2,)
    finally:
        conn.close()


def test_a_raising_read_still_clears_the_flag(tmp_path) -> None:
    """The door clears the flag on the failure path too, not just on success.

    Kills a door that clears the flag only after a successful read: a raising
    window left the connection read-only for every later writer.
    """
    conn = _seeded(tmp_path)
    try:
        with pytest.raises(ValueError, match="boom"):
            with txn_read(conn):
                raise ValueError("boom")
        assert conn.execute("PRAGMA query_only").fetchone() == (0,)
        with txn_write(conn):
            conn.execute("INSERT INTO t (k, v) VALUES (2, 8)")
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone() == (2,)
    finally:
        conn.close()


def test_a_nested_read_joins_the_snapshot_and_stays_read_only(tmp_path) -> None:
    """Reentrancy keeps the outer snapshot and its boundary until the outer exit."""
    conn = _seeded(tmp_path)
    try:
        with txn_read(conn):
            with txn_read(conn):
                assert conn.execute("SELECT v FROM t WHERE k = 1").fetchone() == (7,)
                with pytest.raises(sqlite3.OperationalError, match="readonly"):
                    conn.execute("INSERT INTO t (k, v) VALUES (3, 9)")
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                conn.execute("INSERT INTO t (k, v) VALUES (3, 9)")
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone() == (1,)
    finally:
        conn.close()


def test_a_write_transaction_still_creates_temp_tables(tmp_path) -> None:
    """Only the read door forbids schema changes: writers keep their TEMP tables."""
    conn = _seeded(tmp_path)
    try:
        with txn_write(conn):
            conn.execute("CREATE TEMP TABLE gc (k INTEGER)")
        assert conn.execute("SELECT name FROM sqlite_temp_master").fetchall() == [("gc",)]
    finally:
        conn.close()


def test_a_leaked_read_only_flag_refuses_the_next_write(tmp_path) -> None:
    """A leaked flag is fail-closed: the write door refuses, it never clears it."""
    conn = _seeded(tmp_path)
    try:
        conn.execute("PRAGMA query_only=ON")
        with pytest.raises(WriteRejected, match="query_only"):
            with txn_write(conn):
                conn.execute("INSERT INTO t (k, v) VALUES (2, 8)")
        assert conn.execute("PRAGMA query_only").fetchone() == (1,)
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone() == (1,)
    finally:
        conn.close()


def test_a_write_door_attempt_inside_a_read_door_leaves_it_read_only(tmp_path) -> None:
    """A refused write transaction must not drop the door's own read-only flag."""
    conn = _seeded(tmp_path)
    try:
        with txn_read(conn):
            with pytest.raises(WriteRejected, match="query_only") as caught:
                with txn_write(conn):
                    conn.execute("INSERT INTO t (k, v) VALUES (2, 8)")
            assert "leaked" not in str(caught.value)
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                conn.execute("INSERT INTO t (k, v) VALUES (2, 8)")
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone() == (1,)
    finally:
        conn.close()


def test_a_read_door_on_another_thread_is_not_reported_as_a_leak(tmp_path) -> None:
    """The flag is connection-global: a cross-thread holder is named, never called a leak."""
    conn = _shared_seeded(tmp_path)
    try:
        with _read_door_held_on_another_thread(conn) as holder_ident:
            with pytest.raises(WriteRejected) as caught:
                with txn_write(conn):
                    conn.execute("INSERT INTO t (k, v) VALUES (2, 8)")
            message = str(caught.value)
            assert "leaked" not in message, message
            assert str(holder_ident) in message, message
            assert conn.execute("PRAGMA query_only").fetchone() == (1,)
            assert conn.execute("SELECT COUNT(*) FROM t").fetchone() == (1,)
    finally:
        conn.close()


def test_a_genuine_leak_is_still_named_after_a_cross_thread_door_closes(tmp_path) -> None:
    """The holder record is cleared with the door: a real leak is a leak again."""
    conn = _shared_seeded(tmp_path)
    try:
        with _read_door_held_on_another_thread(conn):
            pass
        conn.execute("PRAGMA query_only=ON")
        with pytest.raises(WriteRejected, match="leaked"):
            with txn_write(conn):
                pass
    finally:
        conn.close()


def test_a_read_door_on_another_connection_never_excuses_this_one(tmp_path) -> None:
    """Holders are per connection: a door elsewhere cannot explain this flag."""
    conn = _shared_seeded(tmp_path, "mine.db")
    other = _shared_seeded(tmp_path, "other.db")
    try:
        with _read_door_held_on_another_thread(other):
            conn.execute("PRAGMA query_only=ON")
            with pytest.raises(WriteRejected, match="leaked"):
                with txn_write(conn):
                    pass
    finally:
        conn.close()
        other.close()


def test_a_colliding_read_leaves_the_surviving_door_enforcing(tmp_path) -> None:
    """The flag follows the holder count: an exit that is not the last leaves it on.

    Kills the unconditional ``OFF`` on every exit and a probe blaming no door.
    """
    conn = _shared_seeded(tmp_path)
    try:
        with _read_door_held_on_another_thread(conn) as holder_ident:
            with pytest.raises(StorageBusy, match="within a transaction"):
                with txn_read(conn):
                    pass
            assert conn.execute("PRAGMA query_only").fetchone() == (1,)
            with pytest.raises(WriteRejected) as caught:
                with txn_write(conn):
                    conn.execute("INSERT INTO t (k, v) VALUES (2, 8)")
            message = str(caught.value)
            assert "leaked" not in message, message
            assert message.rstrip().endswith(f"thread(s) [{holder_ident}]"), message
            assert conn.execute("SELECT COUNT(*) FROM t").fetchone() == (1,)
        assert conn.execute("PRAGMA query_only").fetchone() == (0,)
        with txn_write(conn):
            conn.execute("INSERT INTO t (k, v) VALUES (2, 8)")
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone() == (2,)
    finally:
        conn.close()


def test_a_second_door_never_reissues_the_shared_flag(tmp_path) -> None:
    """The whole hold frames the connection's flag once: one ON, one OFF.

    Kills a second door re-issuing ``ON`` and any exit issuing ``OFF`` while held.
    """
    conn = _shared_seeded(tmp_path)
    trace: list[str] = []
    try:
        conn.set_trace_callback(trace.append)
        with _read_door_held_on_another_thread(conn):
            with pytest.raises(StorageBusy, match="within a transaction"):
                with txn_read(conn):
                    pass
            assert trace.count("PRAGMA query_only=ON") == 1, trace
            assert trace.count("PRAGMA query_only=OFF") == 0, trace
        assert trace.count("PRAGMA query_only=OFF") == 1, trace
    finally:
        conn.set_trace_callback(None)
        conn.close()


def _flip_watching_the_lock(seen: list[tuple[int, bool]]) -> Callable[[int], None]:
    """A flag flip that records, per call, whether another thread could take the registry lock."""

    def flip(value: int) -> None:
        observed: list[bool] = []

        def look() -> None:
            observed.append(read_door_registry.lock_held_elsewhere())

        watcher = threading.Thread(target=look, daemon=True)
        watcher.start()
        watcher.join()
        seen.append((value, observed[0]))

    return flip


def test_both_flag_flips_run_inside_the_registry_lock(tmp_path) -> None:
    """Both flips run inside the registry lock, so no second door can interleave.

    Kills ``enter`` or ``leave`` calling ``flip`` after its critical section: a
    waiter then takes the lock between the holder change and the flag it implies.
    """
    conn = _shared_seeded(tmp_path)
    seen: list[tuple[int, bool]] = []
    flip = _flip_watching_the_lock(seen)
    try:
        read_door_registry.enter(conn, threading.get_ident(), flip)
        read_door_registry.leave(conn, threading.get_ident(), flip)
    finally:
        conn.close()
    assert seen == [(1, True), (0, True)], seen


def test_a_vanished_holder_does_not_keep_the_flag_on(tmp_path) -> None:
    """A vanished holder stops counting, so the last live exit still flips the flag off.

    Kills ``leave`` counting a vanished ident as a holder (a wedge); the ``enter``
    filter is unreachable-code defence, since a dead thread can never exit its door.
    """
    conn = _shared_seeded(tmp_path)
    seen: list[tuple[int, bool]] = []
    flip = _flip_watching_the_lock(seen)
    vanished = -1  # never a live thread's ident, so the row holds a holder that is gone
    try:
        read_door_registry.enter(conn, threading.get_ident(), flip)
        read_door_registry.enter(conn, vanished, flip)
        read_door_registry.leave(conn, threading.get_ident(), flip)
    finally:
        conn.close()
    assert seen == [(1, True), (0, True)], seen
    assert not read_door_registry.live_holders(conn)


def test_a_failed_flag_flip_keeps_the_row_that_authorizes_it(tmp_path) -> None:
    """The row outlives the flip it authorizes, so a clear that raised is retryable.

    Kills dropping the row before its flip: a raising clear then strands the flag with
    no record that anything owns it, and the next exit finds nothing to clear.
    """
    conn = _shared_seeded(tmp_path)
    doors = read_door_registry.__name__
    seen: list[int] = []

    def failing_flip(value: int) -> None:
        seen.append(value)
        if value == 0:
            raise RuntimeError("the connection went away mid-clear")

    try:
        read_door_registry.enter(conn, threading.get_ident(), failing_flip)
        with pytest.raises(RuntimeError, match="went away"):
            read_door_registry.leave(conn, threading.get_ident(), failing_flip)
        assert process_state.owner_has_state(doors), "the failed clear dropped its own record"
        read_door_registry.leave(conn, threading.get_ident(), lambda value: seen.append(value))
        assert not process_state.owner_has_state(doors), "the retried clear kept its row"
    finally:
        conn.close()
    assert seen == [1, 0, 0], seen


def test_a_door_finalized_on_another_thread_leaves_no_holder_row(tmp_path) -> None:
    """The exit drops the ident captured at entry, never the exiting thread's own.

    Kills ``leave`` discarding the exiting thread's ident: a door finalized by another
    thread kept its row, pinning the connection against writes until restart.
    """
    conn = _shared_seeded(tmp_path)
    entered, release = threading.Event(), threading.Event()
    errors: list[BaseException] = []
    door = txn_read(conn)

    def hold_open() -> None:
        try:
            door.__enter__()
            entered.set()
            release.wait(5.0)
        except BaseException as exc:
            errors.append(exc)

    holder = threading.Thread(target=hold_open, daemon=True)
    holder.start()
    try:
        assert entered.wait(5.0), "the read door never opened on the worker thread"
        door.__exit__(None, None, None)  # finalization on this thread, holder still alive
        assert conn.execute("PRAGMA query_only").fetchone() == (0,), "the flag outlived its door"
        assert not read_door_registry.live_holders(conn), "a cross-thread exit kept its row"
        with txn_write(conn):
            conn.execute("INSERT INTO t (k, v) VALUES (2, 8)")
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone() == (2,)
    finally:
        release.set()
        holder.join(5.0)
        conn.close()
    assert not errors, errors


def test_a_process_state_reset_never_drops_a_live_read_door_row(tmp_path) -> None:
    """Reset prunes dead holders and keeps live ones: a live row is not a leak.

    Kills ``_reset`` clearing the whole holder record and a probe that hides a row.
    """
    conn = _shared_seeded(tmp_path)
    doors = read_door_registry.__name__
    try:
        with _read_door_held_on_another_thread(conn) as holder_ident:
            process_state.reset_all_process_state()
            assert conn.execute("PRAGMA query_only").fetchone() == (1,)
            assert process_state.owner_has_state(doors), "the probe hid a held door row"
            with pytest.raises(WriteRejected) as caught:
                with txn_write(conn):
                    pass
            message = str(caught.value)
            assert "leaked" not in message, message
            assert str(holder_ident) in message, message
        assert not process_state.owner_has_state(doors), "the closed door stayed held"
    finally:
        conn.close()


def test_a_refusal_names_only_live_holders(tmp_path) -> None:
    """A row left by a dead thread is pruned from the report, and its flag still clears.

    Kills ``live_holders`` printing a ghost ident, and kills a diagnostic that prunes the
    row: the door's late exit then finds nothing to authorize ``OFF`` and strands the flag.
    """
    conn = _shared_seeded(tmp_path)
    entered = threading.Event()
    errors: list[BaseException] = []
    door = txn_read(conn)

    def hold_and_return() -> None:
        try:
            door.__enter__()  # never exited: the row outlives the thread
            entered.set()
        except BaseException as exc:
            errors.append(exc)

    ghost = threading.Thread(target=hold_and_return, daemon=True)
    ghost.start()
    assert entered.wait(5.0), "the read door never opened on the worker thread"
    ghost.join(5.0)
    try:
        assert not ghost.is_alive(), "the thread that left the row must be dead"
        with pytest.raises(WriteRejected, match="leaked"):
            with txn_write(conn):
                pass
        door.__exit__(None, None, None)
        assert conn.execute("PRAGMA query_only").fetchone() == (0,), "a pruned row stranded the flag"
        with txn_write(conn):
            conn.execute("INSERT INTO t (k, v) VALUES (2, 8)")
    finally:
        conn.close()
    assert not errors, errors


def test_a_refused_write_leaves_no_transaction_row(tmp_path) -> None:
    """A write refused before it opened holds nothing: state is not registered first.

    Kills ``txn_write`` recording a row before its refusal checks: the row pinned
    the connection in the registry for the life of the process.
    """
    conn = _shared_seeded(tmp_path)
    try:
        conn.execute("PRAGMA query_only=ON")
        with pytest.raises(WriteRejected, match="leaked"):
            with txn_write(conn):
                pass
        assert safe_db._held_state(conn) is None, "a refused write registered state"
        conn.execute("PRAGMA query_only=OFF")
        with txn_write(conn):
            conn.execute("INSERT INTO t (k, v) VALUES (2, 8)")
        assert safe_db._held_state(conn) is None, "a completed write kept its row"
    finally:
        conn.close()
