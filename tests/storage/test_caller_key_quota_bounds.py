"""The key store's quota door: a quota it cannot represent is refused, never coerced."""

from __future__ import annotations

from contextlib import closing

import pytest

from crawlutron.storage.caller_key_store import CallerKeyStore


@pytest.mark.parametrize(
    ("pages", "concurrency"),
    [(True, 0), (0, True), (-1, 0), (0, -2), (1.5, 0)],
    ids=["pages_bool", "concurrency_bool", "pages_negative", "concurrency_negative", "pages_fractional"],
)
def test_a_quota_the_store_cannot_represent_is_refused(tmp_path, pages, concurrency):
    """The store is a construction site too: a bool is not a quota anywhere."""
    with closing(CallerKeyStore(tmp_path / "keys.db")) as store:
        with pytest.raises(ValueError, match="key quotas must be"):
            store.issue_key("agent-bad", max_pages=pages, max_concurrency=concurrency)
        assert store.list_keys() == []


@pytest.mark.parametrize("pages", [0, 5], ids=["unbounded", "bounded"])
def test_an_issued_key_round_trips_its_exact_page_bound(tmp_path, pages):
    """Zero stays the no-cap sentinel on the way in and out; a bound is untouched."""
    with closing(CallerKeyStore(tmp_path / "keys.db")) as store:
        issued = store.issue_key("agent-exact", max_pages=pages)
        assert issued.max_pages == pages
        record = store.get_for_id(issued.key_id)
        assert record is not None
        assert record.max_pages == pages
