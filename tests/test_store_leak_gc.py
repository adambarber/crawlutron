"""Store-leak ledger collection policy (#2359): the closed-only early-out.

The per-test check runs per connection-bearing test; a ledger already proved closed
needs no full-heap collect, while unclosed and unknown entries keep the collect.
"""

from __future__ import annotations

import gc
import sqlite3
import weakref
from dataclasses import dataclass

from tests._store_leak_ledger import (
    _NO_OWNER,
    _REAL_CONNECT,
    _forget_connection,
    _RecordedConnection,
    live_ledgered_sites,
    live_sites_among,
)
from tests._store_leak_session import _isolated_session_ledger, _seed_ledger


@dataclass
class _Holder:
    """A cyclic holder whose finalizer never closes the connection it holds."""

    conn: sqlite3.Connection
    cycle: object = None


def _count_gc_collects(monkeypatch) -> list[int]:
    """Count every gc.collect the ledger runs, delegating to the real collect."""
    calls: list[int] = []
    real_collect = gc.collect

    def counting(*args, **kwargs):
        calls.append(1)
        return real_collect(*args, **kwargs)

    monkeypatch.setattr(gc, "collect", counting)
    return calls


def test_a_closed_only_ledger_runs_zero_gc_collects(monkeypatch) -> None:
    """QUIET: every tracked entry is a closed _RecordedConnection: no collect runs."""
    conn = _REAL_CONNECT(":memory:", factory=_RecordedConnection)
    conn.close()
    assert conn.recorded_closed is True
    calls = _count_gc_collects(monkeypatch)
    try:
        with _isolated_session_ledger():
            _seed_ledger(conn, _NO_OWNER)
            assert live_sites_among({id(conn): conn}) == {}
            assert live_ledgered_sites() == []
    finally:
        _forget_connection(conn)
    assert calls == [], f"closed-only ledger ran {len(calls)} gc.collect call(s)"


def test_the_gc_early_out_distinguishes_recorded_closed_unclosed_and_unknown(monkeypatch) -> None:
    """Three states: only recorded-closed skips collect; unclosed and unknown collect."""
    calls = _count_gc_collects(monkeypatch)
    closed = _REAL_CONNECT(":memory:", factory=_RecordedConnection)
    open_recorded = _REAL_CONNECT(":memory:", factory=_RecordedConnection)
    unknown_closed = _REAL_CONNECT(":memory:")
    unknown_open = _REAL_CONNECT(":memory:")
    closed.close()
    unknown_closed.close()
    try:
        with _isolated_session_ledger():
            for conn in (closed, open_recorded, unknown_closed, unknown_open):
                _seed_ledger(conn, _NO_OWNER)
            assert live_sites_among({id(closed): closed}) == {}
            assert calls == []
            assert live_sites_among({id(open_recorded): open_recorded}) == {
                id(open_recorded): "planted leftover"
            }
            assert calls == [1]
            assert live_sites_among({id(unknown_closed): unknown_closed}) == {}
            assert calls == [1, 1]
            assert live_sites_among({id(unknown_open): unknown_open}) == {
                id(unknown_open): "planted leftover"
            }
            assert calls == [1, 1, 1]
    finally:
        open_recorded.close()
        unknown_open.close()
        for conn in (closed, open_recorded, unknown_closed, unknown_open):
            _forget_connection(conn)


def test_a_planted_unclosed_finalizer_held_connection_still_reds(monkeypatch) -> None:
    """MUST RED: an unclosed connection in a finalized cycle stays flagged and collects once.

    Mutant: an early-out that skips gc and flagging unconditionally returns {} and reds.
    """
    calls = _count_gc_collects(monkeypatch)
    finalized: list[bool] = []
    conn = _REAL_CONNECT(":memory:", factory=_RecordedConnection)
    assert conn.recorded_closed is False
    holder = _Holder(conn)
    holder.cycle = holder
    weakref.finalize(holder, finalized.append, True)
    del holder
    try:
        with _isolated_session_ledger():
            _seed_ledger(conn, _NO_OWNER)
            alive = live_sites_among({id(conn): conn})
        assert alive == {id(conn): "planted leftover"}, f"unclosed leak was silenced: {alive}"
        assert finalized == [True], "the planted finalizer-held cycle was not collected"
        assert calls == [1], f"expected the one collect an unclosed entry needs: {calls}"
    finally:
        conn.close()
        _forget_connection(conn)
