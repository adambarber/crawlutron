"""Staged publications stay out of the policy-suggestions rollup until promoted."""

from __future__ import annotations

from crawlutron.config.settings import CrawlerSettings
from crawlutron.service.policy_suggestions import policy_suggestions
from crawlutron.storage.result_store import CrawlResultStore
from crawlutron.storage.safe_db import allow_on_loop
from tests._policy_harnesses import stored_trace as _stored_trace


async def test_staged_rows_are_not_offered_as_policy_evidence(tmp_path):
    """A staged publication holds no retained response until its terminal CAS wins."""
    store = CrawlResultStore(tmp_path / "staged-rollup.db")
    try:
        with allow_on_loop():
            store.put_staged(
                "crawl_staged",
                _stored_trace("crawl_staged", "https://staged.test/blocked"),
                owner="key_b",
                claim_token="claim-staged",
            )
        assert await store.apayloads_page(limit=10) == []
        assert await store.aretained_count() == 0
        response = await policy_suggestions(result_store=store, settings=CrawlerSettings.from_mapping({}))
        assert response.records_examined == 0
        assert response.suggestions == []
    finally:
        store.close()
