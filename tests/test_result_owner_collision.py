"""Cross-owner collision: the second put raises a named conflict.

#961: INSERT OR REPLACE let one caller overwrite another's row.
"""

import pytest

from crawlutron.storage.result_store import CrawlResultStore, ResultOwnerCollisionError
from tests._clocks import arrange_clock


def _payload(tag="x"):
    return {"request_id": f"crawl_{tag}", "results": [{"status": "success"}]}


def test_cross_owner_collision_raises_and_preserves_first_row():
    """#961: a different-owner put for the same request_id raises."""
    state, clock = arrange_clock()
    store = CrawlResultStore(":memory:", ttl_seconds=3600, max_entries=10, clock=clock)
    try:
        store.put("crawl_a", _payload("a"), owner="owner_alpha")
        result = store.get_for_caller("crawl_a", "owner_alpha")
        assert result == _payload("a")

        with pytest.raises(ResultOwnerCollisionError):
            store.put("crawl_a", _payload("b"), owner="owner_beta")

        # The first row's payload and owner are unchanged.
        assert store.get_for_caller("crawl_a", "owner_alpha") == _payload("a")
        # The second owner sees nothing.
        assert store.get_for_caller("crawl_a", "owner_beta") is None
        # Anonymous get returns the surviving row.
        assert store.get("crawl_a") == _payload("a")
    finally:
        store.close()


def test_anonymous_put_on_a_keyed_row_raises():
    """Owned row then the shared anonymous bucket: also a collision."""
    state, clock = arrange_clock()
    store = CrawlResultStore(":memory:", ttl_seconds=3600, max_entries=10, clock=clock)
    try:
        store.put("crawl_a", _payload("a"), owner="owner_alpha")

        with pytest.raises(ResultOwnerCollisionError):
            store.put("crawl_a", _payload("b"), owner="")

        assert store.get_for_caller("crawl_a", "owner_alpha") == _payload("a")
        assert store.get("crawl_a") == _payload("a")
    finally:
        store.close()


def test_keyed_put_on_an_anonymous_row_raises():
    """Anonymous row then a keyed caller: the shared bucket is claimed too."""
    state, clock = arrange_clock()
    store = CrawlResultStore(":memory:", ttl_seconds=3600, max_entries=10, clock=clock)
    try:
        store.put("crawl_a", _payload("a"), owner="")

        with pytest.raises(ResultOwnerCollisionError):
            store.put("crawl_a", _payload("b"), owner="owner_alpha")

        assert store.get("crawl_a") == _payload("a")
        assert store.get_for_caller("crawl_a", "owner_alpha") is None
    finally:
        store.close()


def test_same_owner_update_still_works():
    """#961: same owner re-put for the same request_id updates normally."""
    state, clock = arrange_clock()
    store = CrawlResultStore(":memory:", ttl_seconds=3600, max_entries=10, clock=clock)
    try:
        store.put("crawl_a", _payload("a"), owner="owner_alpha")
        store.put("crawl_a", _payload("a_v2"), owner="owner_alpha")

        result = store.get_for_caller("crawl_a", "owner_alpha")
        assert result == _payload("a_v2")
    finally:
        store.close()


def test_cross_owner_first_put_no_existing_row_succeeds():
    """A new owner for a new request_id works (no collision when the row is absent)."""
    state, clock = arrange_clock()
    store = CrawlResultStore(":memory:", ttl_seconds=3600, max_entries=10, clock=clock)
    try:
        store.put("crawl_a", _payload("a"), owner="owner_alpha")
        store.put("crawl_b", _payload("b"), owner="owner_beta")

        assert store.get_for_caller("crawl_a", "owner_alpha") == _payload("a")
        assert store.get_for_caller("crawl_b", "owner_beta") == _payload("b")
    finally:
        store.close()
