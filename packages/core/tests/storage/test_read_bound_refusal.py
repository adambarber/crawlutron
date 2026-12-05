"""A refused read must leave the thread's bound stack exactly as it found it.

The stack is thread-local and worker threads are pooled, so a bound pushed for a
refused read charges every later bounded read on that thread.
"""

from __future__ import annotations

import sqlite3

import pytest

from crawlutron.storage.safe_db import ReadRejected, txn_read

ROWS = 5


@pytest.fixture
def pair(tmp_path):
    """Two independent connections: a reader and a second owner of the thread."""
    first = sqlite3.connect(str(tmp_path / "first.db"), isolation_level=None)
    second = sqlite3.connect(str(tmp_path / "second.db"), isolation_level=None)
    for conn in (first, second):
        conn.execute("CREATE TABLE t (k INTEGER PRIMARY KEY, v INTEGER)")
        for k in range(1, ROWS + 1):
            conn.execute("INSERT INTO t (k, v) VALUES (?, ?)", (k, k * 10))
    try:
        yield first, second
    finally:
        first.close()
        second.close()


def _nested_read_refused(first: sqlite3.Connection, second: sqlite3.Connection, outer_rows: int) -> None:
    """Hold a bounded read on one connection and nest a bounded read on another."""
    with txn_read(first, max_rows=outer_rows, owner="outer.request"):
        with pytest.raises(ReadRejected, match="second concurrent read transaction"):
            with txn_read(second, max_rows=100, owner="inner.request"):
                pass


def _read_every_row(conn: sqlite3.Connection, max_rows: int) -> list[tuple[int, int]]:
    """Read the whole seeded table under a cap that is tight but satisfiable."""
    with txn_read(conn, max_rows=max_rows, owner="later.request"):
        return conn.execute("SELECT * FROM t").fetchall()


def test_refused_nested_read_does_not_charge_a_later_bounded_read(pair) -> None:
    """The user-visible symptom: the refused read's cap rejects an unrelated read."""
    first, second = pair
    _nested_read_refused(first, second, outer_rows=1)
    assert len(_read_every_row(first, max_rows=ROWS)) == ROWS


def test_genuine_cap_violation_names_the_cap_its_own_caller_set(pair) -> None:
    """A real violation quotes the caller's cap, never the refused read's."""
    first, second = pair
    _nested_read_refused(first, second, outer_rows=1)
    with pytest.raises(ReadRejected, match="row cap exceeded: 3 > 2"):
        _read_every_row(first, max_rows=2)


def test_same_connection_nested_bound_stops_applying_when_it_exits(pair) -> None:
    """A joined nested read's bound is popped: the outer read is uncapped by it."""
    first, _second = pair
    with txn_read(first, max_rows=ROWS, owner="outer.request"):
        with txn_read(first, max_rows=1, owner="inner.request"):
            pass
        assert first.execute("SELECT * FROM t").fetchall()


def test_same_connection_nested_bound_is_popped_when_its_body_raises(pair) -> None:
    """A raise between the push and the pop still pops: the bound is not leaked."""
    first, _second = pair
    with txn_read(first, max_rows=ROWS, owner="outer.request"):
        with pytest.raises(ValueError, match="boom"):
            with txn_read(first, max_rows=1, owner="inner.request"):
                raise ValueError("boom")
        assert first.execute("SELECT * FROM t").fetchall()


def test_same_connection_nested_bound_still_enforces_its_own_cap(pair) -> None:
    """Joining is not an escape: the inner cap fires, and only while it is held."""
    first, _second = pair
    with txn_read(first, max_rows=ROWS + 3, owner="outer.request"):
        with pytest.raises(ReadRejected, match="row cap exceeded: 2 > 1"):
            with txn_read(first, max_rows=1, owner="inner.request"):
                first.execute("SELECT * FROM t").fetchall()
        assert first.execute("SELECT * FROM t").fetchall()


def test_a_bounded_read_that_hits_its_cap_leaves_nothing_behind(pair) -> None:
    """A cap that fires inside the body still restores the thread for the next read."""
    first, _second = pair
    with pytest.raises(ReadRejected, match="row cap exceeded"):
        _read_every_row(first, max_rows=2)
    with txn_read(first, max_rows=1, owner="later.request"):
        assert first.execute("SELECT * FROM t WHERE k = 1").fetchone() == (1, 10)
