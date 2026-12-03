"""The cookie leak guard must ask the medium actually installed (#1777)."""

from __future__ import annotations

import pytest

from crawlutron.storage.coordination_cookies import SharedCookieStore
from crawlutron.transport import cookie_jar
from crawlutron.transport.cookie_jar import CookieJar
from crawlutron.transport.cookie_store import CookieStore, InMemoryCookieStore
from safe_url.process_state import owner_has_state
from tests._policy_factories import canonical


def _store(tmp_path) -> SharedCookieStore:
    return SharedCookieStore(tmp_path / "cookies.db", encryption_key="test-cookie-key")


def _medium(kind: str, tmp_path) -> CookieStore:
    """One medium per parametrization: the shared table, or the process-local LRU."""
    if kind == "store":
        return _store(tmp_path)
    return InMemoryCookieStore(max_hosts_per_namespace=8)


def _close(medium: CookieStore) -> None:
    """Close the store medium; the in-memory medium owns no resource."""
    close = getattr(medium, "close", None)
    if close is not None:
        close()


def test_the_guard_sees_a_cookie_in_the_installed_store(tmp_path) -> None:
    """Kills mutant: reading the process-local buffer calls a full store clean."""
    owner = "crawlutron.transport.cookie_jar"
    store = _store(tmp_path)
    jar = CookieJar(store)
    cookie_jar.set_global_cookie_jar(jar)
    try:
        assert not owner_has_state(owner), "an empty store must read clean"
        jar.add_cookie_header(canonical("https://example.com/"), "session=abc; Path=/")
        assert owner_has_state(owner), "the guard never asked the medium that was installed"
        store.clear_all()
        assert not owner_has_state(owner), "an emptied store must read clean again"
    finally:
        cookie_jar.set_global_cookie_jar(CookieJar())
        store.close()


def test_the_guard_reads_a_closed_store_as_holding_nothing(tmp_path) -> None:
    """Kills mutant: a raising probe fails teardown in every test that closed the store."""
    owner = "crawlutron.transport.cookie_jar"
    store = _store(tmp_path)
    jar = CookieJar(store)
    jar.add_cookie_header(canonical("https://example.com/"), "session=abc; Path=/")
    cookie_jar.set_global_cookie_jar(jar)
    store.close()
    try:
        assert owner_has_state(owner) is False, "a closed store holds nothing, it does not raise"
    finally:
        cookie_jar.set_global_cookie_jar(CookieJar())


@pytest.mark.parametrize("kind", ["store", "memory"])
def test_both_media_count_cookies_never_slot_rows(kind: str, tmp_path) -> None:
    """Kills mutant: a row-count answer calls a pruned-to-empty slot held (#1777).

    Both media run the same sequence, so a medium that drifts answers a different
    assert rather than passing on its own semantics.
    """
    medium = _medium(kind, tmp_path)
    try:
        assert not medium.has_cookies(), "a fresh medium holds nothing"
        medium.put("", "example.com", {})
        assert not medium.has_cookies(), "an empty slot row is not a cookie"
        medium.merge("", "example.com", {"session": "abc"})
        assert medium.has_cookies(), "one stored cookie must read as held"
        medium.put("", "example.com", {})
        assert not medium.has_cookies(), "a slot pruned to empty holds nothing"
        for index in range(5):
            medium.merge("", f"h{index}.example.com", {"session": f"v{index}"})
        assert medium.has_cookies(), "many cookies must read as held"
        medium.clear_all()
        assert not medium.has_cookies(), "a cleared medium holds nothing"
    finally:
        _close(medium)
