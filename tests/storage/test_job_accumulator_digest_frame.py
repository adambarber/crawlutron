"""The streamed table digest frames exactly like the live-list digest."""

from __future__ import annotations

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.storage.safe_db import txn_write


def test_stream_table_digest_matches_digest_for_empty_and_multi_rows(job_store):
    job = job_store.create("https://digest-frame.test/", CrawlPolicy())
    assert job_store.save(job) is True
    accumulator = job_store._accumulators
    with txn_write(job_store._conn, owner="test"):
        assert accumulator._stream_table_digest(job.job_id, "results") == accumulator._digest([])

    loaded = job_store.load(job.job_id)
    assert loaded is not None
    loaded.results = [
        {"url": "https://digest-frame.test/a", "status": "success", "rank": 1},
        {"url": "https://digest-frame.test/b", "status": "success", "rank": 2},
        {"url": "https://digest-frame.test/c", "status": "failed", "rank": 3},
    ]
    assert job_store.save(loaded) is True
    with txn_write(job_store._conn, owner="test"):
        assert accumulator._stream_table_digest(job.job_id, "results") == accumulator._digest(loaded.results)
