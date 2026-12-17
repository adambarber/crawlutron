"""WAL checkpoint verdict rows: malformed or incomplete PRAGMA replies are refused."""

from __future__ import annotations

import sqlite3

import pytest

from crawlutron.storage import safe_db
from crawlutron.storage.safe_db import StorageBusy, wal_checkpoint


@pytest.mark.parametrize(
    ("verdict", "match"),
    [
        pytest.param(None, "no verdict row", id="no-row"),
        pytest.param((0,), "no verdict row", id="short-row"),
        pytest.param((0, 4, 2), "incomplete: busy=0, log=4, checkpointed=2", id="incomplete"),
    ],
)
def test_wal_checkpoint_refuses_a_malformed_or_incomplete_verdict(monkeypatch, verdict, match) -> None:
    class _VerdictCursor:
        def fetchone(self):
            return verdict

    monkeypatch.setattr(safe_db, "_exec", lambda *_args, **_kwargs: _VerdictCursor())
    conn = sqlite3.connect(":memory:")
    try:
        with pytest.raises(StorageBusy, match=match):
            wal_checkpoint(conn)
    finally:
        conn.close()
