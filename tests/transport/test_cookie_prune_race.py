"""A prune must not lose a cookie a concurrent writer landed mid-slot (#1777)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable

from crawlutron.transport.cookie_jar import TOMBSTONE_WINDOW_SECONDS, CookieJar
from crawlutron.transport.cookie_store import InMemoryCookieStore

_HOST = "example.com"
_DEAD = "dead"
_LIVE = "live"
_RACED = "raced"


def _payload(value: str) -> str:
    """One stored cookie record, far from expiry."""
    return json.dumps(
        {
            "value": value,
            "domain": _HOST,
            "path": "/",
            "expires": time.time() + 3600,
            "secure": False,
            "host_only": True,
        }
    )


def _dead_payload() -> str:
    """One record whose RFC 6265 expiry is in the past: what a deletion leaves behind."""
    return json.dumps(
        {
            "value": "",
            "domain": _HOST,
            "path": "/",
            "expires": 0.0,
            "secure": False,
            "host_only": True,
        }
    )


class _PlantingMedium(InMemoryCookieStore):
    """Plants a concurrent Set-Cookie the instant the prune reaches the medium."""

    def __init__(self, **kwargs: int) -> None:
        super().__init__(**kwargs)
        self.plant = True

    def _plant_now(self) -> None:
        if self.plant:
            self.plant = False
            super().merge("", _HOST, {_RACED: _payload("raced")})

    def load(self, namespace: str, host: str) -> dict[str, str]:
        slot = super().load(namespace, host)
        self._plant_now()
        return slot

    def retain(self, namespace: str, host: str, keep: Callable[[str, str], bool]) -> int:
        self._plant_now()
        return super().retain(namespace, host, keep)


class _RacingJar(CookieJar):
    """A jar whose medium is the injected planting store."""

    def __init__(self, medium: _PlantingMedium) -> None:
        super().__init__()
        self._planting = medium

    @property
    def _medium(self) -> _PlantingMedium:
        """The injected medium, so the prune reaches the planting store."""
        return self._planting


def _jar_with_a_tombstone(medium: _PlantingMedium) -> CookieJar:
    """A jar holding one dead cookie, one live one, and an old tombstone for ``dead``."""
    jar = _RacingJar(medium)
    medium.merge("", _HOST, {_DEAD: _dead_payload(), _LIVE: _payload("live")})
    jar._deleted[("", _HOST)] = {_DEAD: 0.0}
    return jar


def test_a_prune_keeps_a_cookie_written_between_its_read_and_write() -> None:
    """Kills mutant: reaping by rewriting the whole slot drops the concurrent write."""
    medium = _PlantingMedium(max_hosts_per_namespace=8)
    jar = _jar_with_a_tombstone(medium)
    jar._prune_deleted(now=time.time() + TOMBSTONE_WINDOW_SECONDS + 1)
    slot = medium.load("", _HOST)
    assert _RACED in slot, "the prune dropped a cookie a concurrent writer had just stored"
    assert _LIVE in slot
    assert _DEAD not in slot
