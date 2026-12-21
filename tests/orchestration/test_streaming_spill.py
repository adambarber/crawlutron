"""Streaming spill: page results persist as each batch completes.

Peak memory scales with batch size, not total pages; ``crawl_request`` writes one spill row per page
through the injected store, and the response reassembles from the rows in submission order.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

from crawlutron.storage.result_store import CrawlSpillStore
from tests._assertions import wire_results
from tests._fetcher_factories import crawled_results
from tests._result_equivalence import response_equivalent_result, response_equivalent_results


def _pages():
    return {
        "/": (
            200,
            '<html><body><a href="/a">a</a><a href="https://instagram.com/city">ig</a></body></html>',
            "text/html",
        ),
        "/a": (200, "<html>aaa</html>", "text/html"),
    }


def _policy(scope=True):
    """The policy half of the crawl, as (limits, policy) for crawled_results."""
    policy: dict[str, object] = {}
    if scope:
        # keep the crawl on the seed host so instagram stays recorded-but-unfetched
        policy["scope"] = "https://example.com/"
    return {"max_depth": 1, "max_pages": 10}, policy


async def _crawl(*, scope=True, **kwargs):
    limits, policy = _policy(scope)
    return await crawled_results(_pages(), limits=limits, policy=policy, **kwargs)


def _row_count(db_path) -> int:
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute("SELECT COUNT(*) FROM crawl_spills").fetchone()[0]


async def test_the_store_gets_one_spill_row_per_page(tmp_path):
    store = CrawlSpillStore(tmp_path / "spills.db")
    try:
        out = await _crawl(spill_store=store)
        assert _row_count(tmp_path / "spills.db") == len(out["results"])
    finally:
        store.close()


async def test_response_equivalent_with_and_without_store(tmp_path):
    straight = await _crawl()
    store = CrawlSpillStore(tmp_path / "spills.db")
    try:
        spilled = await _crawl(spill_store=store)
        assert response_equivalent_results(wire_results(straight)) == response_equivalent_results(
            wire_results(spilled)
        )
        assert straight["submitted_count"] == spilled["submitted_count"]
    finally:
        store.close()


from crawlutron.models.json_value import JsonValue


def test_equivalence_projection_ignores_observation_timing_but_not_data():
    """Kills wall-clock timing drift and a projection that hides a real data change."""
    baseline: dict[str, JsonValue] = {
        "original_url": "https://example.com/a",
        "text": "body",
        "diagnostics": {"extraction_ms": 1, "content_metrics": {"visible_text_length": 4}},
    }
    later: dict[str, JsonValue] = {
        "original_url": "https://example.com/a",
        "text": "body",
        "diagnostics": {"extraction_ms": 97, "content_metrics": {"visible_text_length": 4}},
    }
    changed: dict[str, JsonValue] = {
        "original_url": "https://example.com/a",
        "text": "other",
        "diagnostics": {"extraction_ms": 1, "content_metrics": {"visible_text_length": 5}},
    }
    assert response_equivalent_result(baseline) == response_equivalent_result(later)
    assert response_equivalent_result(baseline) != response_equivalent_result(changed)
