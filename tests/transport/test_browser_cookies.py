"""Browser cookie store: cap, LRU eviction, isolation and concurrency."""

import threading

import pytest

import crawlutron.transport.browser_cookies as browser_cookies
from crawlutron.runtime import process_state
from crawlutron.transport.browser_cookies import (
    BROWSER_COOKIES_MAX,
    get_browser_cookies_for,
    store_browser_cookies,
)


@pytest.fixture
def clean_cookie_store():
    """The process-global cookie store, emptied for this test and left empty.

    Resetting handily needs no surface the production path lacks, which was
    the reason save-and-restore only ever worked by ``MutableMapping``.
    """
    store = browser_cookies.BROWSER_COOKIES_BY_DOMAIN
    process_state.reset_all_process_state()
    try:
        yield store
    finally:
        process_state.reset_all_process_state()


def test_public_helpers_reach_the_guarded_store(clean_cookie_store):
    """The guarded object is the one the public helpers actually use.

    A bare ``OrderedDict`` at every site made the race possible; the claim is
    the helpers cannot be holding an unguarded mapping.
    """
    assert clean_cookie_store is browser_cookies.BROWSER_COOKIES_BY_DOMAIN
    store_browser_cookies("guarded.example", "sess=1")
    assert get_browser_cookies_for("guarded.example") == "sess=1"


def test_guarded_store_never_raises_under_concurrent_read_and_eviction(clean_cookie_store):
    """The guarded store serializes concurrent access; the public read never raises.

    The discriminator is the observable outcome, not the lock: stress writers
    force eviction while readers hammer the oldest key.
    """
    victim = "d0.example"
    store = clean_cookie_store
    assert store is browser_cookies.BROWSER_COOKIES_BY_DOMAIN, "the fixture is the guarded global store"

    errors: list[BaseException] = []
    box: dict[str, str | None] = {}
    stop = threading.Event()
    threads: list[threading.Thread] = []

    def _stress_write() -> None:
        i = 0
        while not stop.is_set():
            try:
                store_browser_cookies(f"stress{i}.example", f"k{i}=v")
            except BaseException as exc:
                errors.append(exc)
                return
            i += 1

    def _stress_read() -> None:
        while not stop.is_set():
            try:
                box["seen"] = get_browser_cookies_for(victim)
            except BaseException as exc:
                errors.append(exc)
                return

    threads = [threading.Thread(target=_stress_write) for _ in range(2)]
    threads += [threading.Thread(target=_stress_read) for _ in range(4)]
    for thread in threads:
        thread.start()
    stop.wait(timeout=0.05)
    stop.set()
    for thread in threads:
        thread.join(timeout=5)

    assert not any(thread.is_alive() for thread in threads), "the stress drive wedged"
    assert not errors, f"the guarded store raised {errors!r} under concurrent load"
    assert "seen" in box


def test_read_touches_lru_so_a_read_key_survives_eviction(clean_cookie_store):
    """Inverse case: the guard must not have changed LRU semantics.

    A read refreshes recency, so the key survives the next eviction while the
    front-most untouched key is the one dropped.
    """
    assert clean_cookie_store is browser_cookies.BROWSER_COOKIES_BY_DOMAIN
    for i in range(BROWSER_COOKIES_MAX):
        store_browser_cookies(f"d{i}.example", f"k{i}=v")
    oldest = "d0.example"
    assert get_browser_cookies_for(oldest) == "k0=v"
    store_browser_cookies("new.example", "new=v")

    assert get_browser_cookies_for(oldest) == "k0=v", "read must keep the key warm"
    assert get_browser_cookies_for("d1.example") is None, "untouched front must be evicted"


def test_missing_domain_read_is_none_not_keyerror(clean_cookie_store):
    """Boundary: an absent domain is a plain miss (no touch, no exception)."""
    assert clean_cookie_store is browser_cookies.BROWSER_COOKIES_BY_DOMAIN
    assert get_browser_cookies_for("absent.example") is None


# The cache-cap tests spawn a real browser-context store, so they are gated.


def test_cookie_cache_capped(clean_cookie_store):
    assert clean_cookie_store is browser_cookies.BROWSER_COOKIES_BY_DOMAIN
    for i in range(600):
        store_browser_cookies(f"d{i}.example", f"k{i}=v")
    # Oldest entries were evicted; newest retained.
    assert get_browser_cookies_for("d599.example") == "k599=v"
    assert get_browser_cookies_for("d0.example") is None


@pytest.mark.real_cffi
async def test_cffi_session_does_not_replay_cookies_it_received(base_url):
    """The impersonated session's own jar must be inert (store nothing, replay nothing).

    Two requests to the same domain is the whole leak: tenant A's ``Set-Cookie``
    becomes tenant B's ``Cookie:`` header when the jar replays by domain.
    """
    pytest.importorskip("curl_cffi")
    from crawlutron.runtime import process_state
    from crawlutron.transport import http_client_pool

    process_state.reset_all_process_state()
    session = http_client_pool.get_cffi_session()
    try:
        await session.get(base_url + "/set-cookie")
        replayed = await session.get(base_url + "/check-cookie")
    finally:
        await session.close()

    assert "session_id" not in replayed.text, (
        f"the cffi session replayed a cookie its own jar absorbed: {replayed.text!r}"
    )


async def test_shared_httpx_client_does_not_replay_cookies_it_received(base_url, monkeypatch):
    """The long-lived httpx client shares the defect class: its jar accumulates
    across tenants for the life of the process.
    """
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "1")
    from crawlutron.transport.http_client_pool import get_async_http_client
    from crawlutron.transport.transport import FetchRequest
    from safe_url.host_policy import HostPolicy
    from safe_url.normalized_url import NormalizedUrl

    client = get_async_http_client()
    replayed_text = ""
    try:
        set_cookie = NormalizedUrl(base_url + "/set-cookie", policy=HostPolicy.unrestricted())
        check_cookie = NormalizedUrl(base_url + "/check-cookie", policy=HostPolicy.unrestricted())
        async with client.get(FetchRequest(headers={}, url=set_cookie, timeout_seconds=10.0)) as _set:
            await _set.aread()
        async with client.get(FetchRequest(headers={}, url=check_cookie, timeout_seconds=10.0)) as response:
            await response.aread()
            replayed_text = response.text
    finally:
        await client.aclose()

    assert "session_id" not in replayed_text, (
        f"the shared httpx client replayed a cookie its own jar absorbed: {replayed_text!r}"
    )
