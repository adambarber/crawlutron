"""Cookie-slot retention evicts the oldest host, never the just-written one."""

from __future__ import annotations

import itertools
import json
from contextlib import closing
from pathlib import Path

import pytest

from crawlutron.storage import coordination_cookies
from crawlutron.storage.coordination_cookies import SharedCookieStore


def test_merge_keeps_newest_host_at_capacity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With identical clocks, the lexically smallest host is the eviction victim."""
    monkeypatch.setattr(coordination_cookies.time, "time", lambda: 1000.0)
    with closing(SharedCookieStore(tmp_path / "cookies.db", max_hosts=2)) as store:
        for host in ("a.example", "b.example"):
            store.merge("", host, {"sid": host})

        store.merge("", "c.example", {"sid": "c.example"})

        assert set(store.slots_for_namespace("")) == {"b.example", "c.example"}


def test_merge_evicts_the_least_recently_used_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Touching an old slot moves it past the retention boundary, not into it."""
    clocks = itertools.count(1000.0, 1.0)
    monkeypatch.setattr(coordination_cookies.time, "time", lambda: next(clocks))
    with closing(SharedCookieStore(tmp_path / "cookies.db", max_hosts=2)) as store:
        store.merge("", "a.example", {"sid": "a"})
        store.merge("", "b.example", {"sid": "b"})
        store.merge("", "a.example", {"sid": "a2"})

        store.merge("", "c.example", {"sid": "c"})

        assert set(store.slots_for_namespace("")) == {"a.example", "c.example"}


def _slot_bytes(store: SharedCookieStore, namespace: str, host: str) -> int:
    """One slot's stored JSON size in bytes, read back through the store."""
    return len(json.dumps(store.load(namespace, host)).encode("utf-8"))


def test_merge_bounds_one_slot_to_the_byte_cap(tmp_path: Path) -> None:
    """Hostile Set-Cookie output cannot grow a slot past its byte cap (#1026).

    The newest cookie wins the budget: the older oversized slot is evicted.
    """
    with closing(SharedCookieStore(tmp_path / "cookies.db", max_slot_bytes=400)) as store:
        store.merge("", "example.com", {"old": "x" * 200})

        store.merge("", "example.com", {"new": "y" * 200})

        assert _slot_bytes(store, "", "example.com") <= 400
        assert "new" in store.load("", "example.com")


def test_merge_refuses_a_cookie_larger_than_the_slot_cap(tmp_path: Path) -> None:
    """An oversized single cookie is refused; the live slot is not wiped for it."""
    with closing(SharedCookieStore(tmp_path / "cookies.db", max_slot_bytes=64)) as store:
        store.merge("", "example.com", {"ok": "1"})

        store.merge("", "example.com", {"huge": "z" * 1024})

        assert store.load("", "example.com") == {"ok": "1"}
