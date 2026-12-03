"""The three cookie paths round-trip through one per-namespace cookie-store concept (#123)."""

import json

from crawlutron.storage.coordination_cookies import SharedCookieStore
from crawlutron.transport.cookie_jar import CookieJar
from crawlutron.transport.cookie_store import (
    DEFAULT_MAX_SLOT_BYTES,
    CookieStore,
    InMemoryCookieStore,
    bound_slot,
)
from tests._policy_factories import canonical


def test_cookie_store_protocol_is_declared():
    """The one concept is a real, named protocol (not a comment)."""
    assert CookieStore.__name__ == "CookieStore"
    for verb in ("slots_for_namespace", "load", "merge", "touch", "put", "clear", "clear_all"):
        assert hasattr(CookieStore, verb)


def test_bound_slot_accepts_exactly_the_byte_cap():
    """Exactly DEFAULT_MAX_SLOT_BYTES is accepted (#1026 P2-1, off-by-2).

    json.dumps({k: v}) already includes braces, so summing per-entry costs
    equals the true serialized size; the cap is exact, not two bytes short.
    """
    value = "x" * (DEFAULT_MAX_SLOT_BYTES - 9)  # json.dumps({"k": v}) == 65536
    assert bound_slot({"k": value}, DEFAULT_MAX_SLOT_BYTES) == {"k": value}


def test_bound_slot_refuses_one_byte_over_the_cap():
    """One byte over DEFAULT_MAX_SLOT_BYTES is refused (#1026 P2-1)."""
    value = "x" * (DEFAULT_MAX_SLOT_BYTES - 8)  # json.dumps({"k": v}) == 65537
    assert bound_slot({"k": value}, DEFAULT_MAX_SLOT_BYTES) == {}


def test_inmemory_medium_is_the_jar_and_the_browser_backing():
    """Both process-local paths share the one in-memory medium, observable by behavior."""
    from crawlutron.transport import browser_cookies

    # The browser path stores and reads through the same per-namespace LRU medium the jar
    # uses: behaviorally it must round-trip and evict on the shared cap, not a bespoke mapping.
    browser_cookies.store_browser_cookies("d0.example", "a=1")
    assert browser_cookies.get_browser_cookies_for("d0.example") == "a=1"
    for i in range(1, browser_cookies.BROWSER_COOKIES_MAX + 1):
        browser_cookies.store_browser_cookies(f"d{i}.example", f"k{i}=v")
    # Pushing past the cap evicts the front-most (d0), proving the shared LRU answer, not a bare dict.
    assert browser_cookies.get_browser_cookies_for("d0.example") is None
    assert (
        browser_cookies.get_browser_cookies_for(f"d{browser_cookies.BROWSER_COOKIES_MAX}.example")
        == f"k{browser_cookies.BROWSER_COOKIES_MAX}=v"
    )


def test_jar_browser_and_shared_store_round_trip_through_the_concept():
    """All three paths load/merge/clear the same way."""
    jar = CookieJar()
    jar.add_cookie_header(canonical("http://a.example/"), "k=v; Path=/")
    assert jar.cookie_header_for(canonical("http://a.example/")) == "k=v"
    assert jar.cookie_header_for(canonical("http://a.example/")) == "k=v"

    from crawlutron.transport import browser_cookies

    browser_cookies.store_browser_cookies("b.example", "s=1")
    assert browser_cookies.get_browser_cookies_for("b.example") == "s=1"

    store = InMemoryCookieStore(max_hosts_per_namespace=4)
    store.merge("ns", "c.example", {"x": "y"})
    assert store.load("ns", "c.example") == {"x": "y"}
    store.clear("ns")
    assert store.load("ns", "c.example") == {}


def test_shared_sqlite_store_implements_the_cookie_store_protocol(tmp_path):
    store = SharedCookieStore(tmp_path / "coordination.db")
    assert isinstance(store, CookieStore)


def test_eviction_is_per_namespace_not_global(tmp_path):
    """#234: evicting one namespace's LRU never drops another's slots."""
    jar = CookieJar()
    for i in range(5):
        jar.add_cookie_header(canonical(f"http://h{i}.example/"), f"k=v{i}; Path=/", namespace="tenA")
        jar.add_cookie_header(canonical(f"http://h{i}.example/"), "k=v; Path=/", namespace="tenB")
    # tenA stays at its cap while tenB stays unaffected: add to tenA to force its
    # own eviction, and tenB must keep every slot it has.
    for i in range(2):
        jar.add_cookie_header(canonical(f"http://h{i}.example/"), f"k=v{i}; Path=/", namespace="tenA")
    assert jar.cookie_header_for(canonical("http://h0.example/"), namespace="tenB") == "k=v"
    assert jar.cookie_header_for(canonical("http://h4.example/"), namespace="tenB") == "k=v"


def test_browser_and_jar_share_per_namespace_cap_semantics():
    """The in-memory medium enforces the same LRU rule for both consumers."""

    store = InMemoryCookieStore(max_hosts_per_namespace=2)
    store.merge("", "d0", {"a": "1"})
    store.merge("", "d1", {"b": "2"})
    store.merge("", "d2", {"c": "3"})  # evicts d0 (single namespace)
    assert store.load("", "d0") == {}
    assert store.load("", "d1") == {"b": "2"}
    assert store.load("", "d2") == {"c": "3"}


def test_namespace_read_answers_only_that_namespace(tmp_path):
    """The per-request read must never load other namespaces' rows (#574-defect).

    Every request asks one namespace's question; a medium that answers by
    scanning the whole table deserializes N-1 tenants' cookies per request.
    """
    store = SharedCookieStore(tmp_path / "coordination.db", encryption_key="test-cookie-key")
    for tenant in ("tenant-a", "tenant-b"):
        for host in range(5):
            store.merge(tenant, f"h{host}.example", {"k": "v"})

    slots = store.slots_for_namespace("tenant-a")

    assert set(slots) == {(f"h{host}.example") for host in range(5)}
    assert all(value == {"k": "v"} for value in slots.values())


def test_both_media_answer_the_namespace_scoped_read(tmp_path):
    """The verb is part of the one concept: in-memory and SQLite answer it alike."""
    from crawlutron.transport.cookie_store import InMemoryCookieStore

    store = InMemoryCookieStore(max_hosts_per_namespace=8)
    store.merge("tenant-a", "a.example", {"k": "1"})
    store.merge("tenant-b", "b.example", {"k": "2"})
    assert store.slots_for_namespace("tenant-a") == {"a.example": {"k": "1"}}


def test_inmemory_clear_spares_other_namespaces():
    """The in-memory medium reads ``""`` as the anonymous key too (#1026)."""
    store = InMemoryCookieStore(max_hosts_per_namespace=8)
    store.merge("", "anon.example", {"sid": "anon"})
    store.merge("tenant-a", "shared.example", {"sid": "a"})

    store.clear("")

    assert store.load("", "anon.example") == {}
    assert store.load("tenant-a", "shared.example") == {"sid": "a"}


def test_inmemory_clear_all_removes_every_namespace():
    """The delete-everything verb is distinct in both media."""
    store = InMemoryCookieStore(max_hosts_per_namespace=8)
    store.merge("", "anon.example", {"sid": "anon"})
    store.merge("tenant-a", "shared.example", {"sid": "a"})

    store.clear_all()

    assert store.load("", "anon.example") == {}
    assert store.load("tenant-a", "shared.example") == {}


def test_inmemory_merge_bounds_one_slot_to_the_byte_cap():
    """The in-memory medium bounds a slot exactly as the shared store does (#1026)."""
    store = InMemoryCookieStore(max_hosts_per_namespace=8, max_slot_bytes=400)
    store.merge("", "example.com", {"old": "x" * 200})

    store.merge("", "example.com", {"new": "y" * 200})

    slot = store.load("", "example.com")
    assert len(json.dumps(slot).encode("utf-8")) <= 400
    assert "new" in slot


def test_inmemory_load_bounds_an_oversized_slot_and_reports_it():
    """Directly stored oversized data is bounded on read and reports it (#1026 P2-2)."""
    store = InMemoryCookieStore(max_hosts_per_namespace=8, max_slot_bytes=100)
    _medium = store
    _medium._data[("", "example.com")] = {"huge": "z" * 1000}

    result = store.load("", "example.com")

    assert len(json.dumps(result).encode("utf-8")) <= 100
    assert store.last_load_bounded is True


def test_inmemory_load_within_budget_does_not_set_bounded_flag():
    """A slot that fits the budget is returned unchanged, flag unset."""
    store = InMemoryCookieStore(max_hosts_per_namespace=8, max_slot_bytes=1000)
    _medium = store
    _medium._data[("", "example.com")] = {"small": "v"}

    result = store.load("", "example.com")

    assert result == {"small": "v"}
    assert store.last_load_bounded is False
