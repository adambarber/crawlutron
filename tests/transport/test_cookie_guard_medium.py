"""The cookie leak guard must ask the medium actually installed (#1777)."""

from __future__ import annotations

from crawlutron.storage.coordination_cookies import SharedCookieStore
from crawlutron.transport import cookie_jar
from crawlutron.transport.cookie_jar import CookieJar
from safe_url.process_state import owner_has_state
from tests._policy_factories import canonical


def _store(tmp_path) -> SharedCookieStore:
    return SharedCookieStore(tmp_path / "cookies.db", encryption_key="test-cookie-key")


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
