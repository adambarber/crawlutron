"""One cookie-store concept and its two media: in-memory LRU and SQLite (SharedCookieStore)."""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from typing import Protocol, runtime_checkable

from crawlutron.safety.json_safe import dump_json

# One slot's encoded payload budget: a hostile ``Set-Cookie`` stream cannot grow
# a single (namespace, host) slot past this, however many cookies it feeds.
DEFAULT_MAX_SLOT_BYTES = 64 * 1024


def bound_slot(cookies: Mapping[str, str], max_bytes: int) -> dict[str, str]:
    """The newest entries whose encoded JSON fits ``max_bytes``.

    Sum of each entry's dump_json({k: v}) equals the true serialized size;
    the rendering already includes braces and separators.
    """
    budget = max(2, int(max_bytes))
    kept: list[tuple[str, str]] = []
    used = 0
    for key, value in reversed(list(cookies.items())):
        cost = len(dump_json({key: value}).encode("utf-8"))
        if used + cost > budget:
            continue
        kept.append((key, value))
        used += cost
    kept.reverse()
    return dict(kept)


@runtime_checkable
class CookieStore(Protocol):
    """A per-namespace cookie store: namespace-scoped read, read+touch, union write, replace, clear."""

    def slots_for_namespace(self, namespace: str) -> dict[str, dict[str, str]]:
        """One namespace's slots as {host: cookies}; never another namespace's rows."""
        ...

    def load(self, namespace: str, host: str) -> dict[str, str]: ...

    def merge(self, namespace: str, host: str, cookies: Mapping[str, str]) -> None: ...

    def touch(self, namespace: str, host: str) -> None:
        """Mark one slot recently used (the read path)."""
        ...

    def put(self, namespace: str, host: str, value: Mapping[str, str]) -> None: ...

    def retain(self, namespace: str, host: str, keep: Callable[[str, str], bool]) -> int:
        """Drop this slot's entries the predicate rejects; it decides under the store lock."""
        ...

    def has_cookies(self) -> bool:
        """Whether any namespace in this medium holds at least one cookie."""
        ...

    def clear(self, namespace: str = "") -> None:
        """Clear exactly one namespace; ``""`` is the anonymous key, never "all"."""
        ...

    def clear_all(self) -> None:
        """Clear every namespace."""
        ...


class InMemoryCookieStore:
    """The process-local cookie medium: per-namespace LRU, thread-safe."""

    __slots__ = ("_data", "_lock", "_max", "_max_slot_bytes", "last_load_bounded")

    def __init__(self, *, max_hosts_per_namespace: int, max_slot_bytes: int = DEFAULT_MAX_SLOT_BYTES) -> None:
        self._max = max(1, int(max_hosts_per_namespace))
        self._max_slot_bytes = max(2, int(max_slot_bytes))
        self.last_load_bounded = False
        self._data: OrderedDict[tuple[str, str], dict[str, str]] = OrderedDict()
        self._lock = threading.Lock()

    def load(self, namespace: str, host: str) -> dict[str, str]:
        key = (namespace or "", host)
        with self._lock:
            cookies = dict(self._data.get(key, {}))
            if key in self._data:
                self._data.move_to_end(key)
        bounded = bound_slot(cookies, self._max_slot_bytes)
        self.last_load_bounded = len(bounded) != len(cookies)
        return bounded

    def merge(self, namespace: str, host: str, cookies: Mapping[str, str]) -> None:
        key = (namespace or "", host)
        with self._lock:
            slot = self._data.setdefault(key, {})
            for name in cookies:
                slot.pop(name, None)
            slot.update(cookies)
            self._data[key] = bound_slot(slot, self._max_slot_bytes)
            self._data.move_to_end(key)
            self._evict(key[0])

    def put(self, namespace: str, host: str, value: Mapping[str, str]) -> None:
        """Replace the slot wholesale; a union would merge stale keys.
        Re-storing a known host updates it in place without touching recency, matching
        the plain-mapping semantics the browser path always had (no move-to-end).
        """
        key = (namespace or "", host)
        with self._lock:
            self._data[key] = bound_slot(dict(value), self._max_slot_bytes)
            self._evict(key[0])

    def clear(self, namespace: str = "") -> None:
        """Clear exactly one namespace; ``""`` is the anonymous key, not "all"."""
        target = namespace or ""
        with self._lock:
            for key in [k for k in self._data if k[0] == target]:
                del self._data[key]

    def retain(self, namespace: str, host: str, keep: Callable[[str, str], bool]) -> int:
        """Drop rejected entries under the lock, so a concurrent merge cannot be lost."""
        key = (namespace or "", host)
        with self._lock:
            slot = self._data.get(key)
            if slot is None:
                return 0
            kept = {name: payload for name, payload in slot.items() if keep(name, payload)}
            self._data[key] = kept
            return len(kept)

    def clear_all(self) -> None:
        """Clear every namespace in this medium."""
        with self._lock:
            self._data.clear()

    def touch(self, namespace: str, host: str) -> None:
        """Mark one slot recently used (the read path)."""
        key = (namespace or "", host)
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def has_cookies(self) -> bool:
        """Whether any stored slot still holds a cookie."""
        with self._lock:
            return any(bool(slot) for slot in self._data.values())

    def slots_for_namespace(self, namespace: str) -> dict[str, dict[str, str]]:
        """One namespace's slots as {host: cookies}, copied under the lock."""
        with self._lock:
            return {key[1]: dict(value) for key, value in self._data.items() if key[0] == namespace}

    def _evict(self, namespace: str) -> None:
        stale = [key for key in self._data if key[0] == namespace]
        over = len(stale) - self._max
        for key in stale[: max(0, over)]:
            del self._data[key]
