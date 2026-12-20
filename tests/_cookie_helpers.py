"""Shared cookie-slot cap helpers and legacy cookie-jar writer for tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol

from crawlutron.transport.cookie_store import CookieStore

SLOT_CAP = 400
BOUNDED_LOAD_CAP = 100


class _BoundedCookieStore(CookieStore, Protocol):
    """A cookie store that reports whether its last load was bounded."""

    last_load_bounded: bool


def seed_slot_pair(store: CookieStore) -> None:
    """Write an old and a new 200-byte cookie into one slot; the newest wins."""
    for payload in ({"old": "x" * 200}, {"new": "y" * 200}):
        store.merge("", "example.com", payload)


def assert_slot_capped_with_newest(store: CookieStore, cap: int) -> None:
    """The merged slot stays within ``cap`` bytes and carries the ``new`` cookie."""
    slot = store.load("", "example.com")
    assert len(json.dumps(slot).encode("utf-8")) <= cap
    assert "new" in slot


def assert_oversized_load_bounded(store: _BoundedCookieStore, cap: int) -> None:
    """A directly stored oversized slot loads within ``cap`` bytes and reports it."""
    result = store.load("", "example.com")
    assert len(json.dumps(result).encode("utf-8")) <= cap
    assert store.last_load_bounded is True


def write_legacy_jar(path: str | Path, slots: dict[str, dict[str, str]]) -> None:
    """Write ``slots`` as the legacy jar JSON at ``path``."""
    Path(path).write_text(json.dumps(slots), encoding="utf-8")


__all__ = [
    "BOUNDED_LOAD_CAP",
    "SLOT_CAP",
    "assert_oversized_load_bounded",
    "assert_slot_capped_with_newest",
    "seed_slot_pair",
    "write_legacy_jar",
]
