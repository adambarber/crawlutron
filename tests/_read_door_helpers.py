"""Shared assertions and work-drivers for the read-door test modules."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable

import pytest

from crawlutron.storage.safe_db import WriteRejected, txn_write


def assert_query_only(conn: sqlite3.Connection, expected: int) -> None:
    assert conn.execute("PRAGMA query_only").fetchone() == (expected,)


def assert_row_count(conn: sqlite3.Connection, expected: int) -> None:
    assert conn.execute("SELECT COUNT(*) FROM t").fetchone() == (expected,)


def insert_second_row(conn: sqlite3.Connection) -> None:
    with txn_write(conn):
        conn.execute("INSERT INTO t (k, v) VALUES (2, 8)")


def refused_write_message(conn: sqlite3.Connection) -> str:
    with pytest.raises(WriteRejected) as caught:
        insert_second_row(conn)
    return str(caught.value)


def expect_leak_refusal(conn: sqlite3.Connection) -> None:
    with pytest.raises(WriteRejected, match="leaked"):
        with txn_write(conn):
            pass


def start_guarded(body: Callable[[], None]) -> tuple[threading.Thread, list[BaseException]]:
    errors: list[BaseException] = []

    def guarded() -> None:
        try:
            body()
        except BaseException as exc:
            errors.append(exc)

    return threading.Thread(target=guarded, daemon=True), errors
