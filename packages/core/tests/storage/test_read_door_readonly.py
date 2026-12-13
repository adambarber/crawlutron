"""The read door refuses every write that a read transaction could smuggle.

Pins the read-only boundary itself: a write attempted through `txn_read` never
reaches the database, and the flag enforcing it never outlives the door.
"""

from __future__ import annotations

import sqlite3

import pytest

from crawlutron.storage import safe_db
from crawlutron.storage.safe_db import WriteRejected, txn_read, txn_write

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


def test_a_refused_write_leaves_no_transaction_row(tmp_path) -> None:
    """A write refused before it opened holds nothing: state is not registered first.

    Kills ``txn_write`` recording a row before its refusal checks: the row pinned
    the connection in the registry for the life of the process.
    """
    conn = _seeded(tmp_path)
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
