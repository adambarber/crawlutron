"""Page-first job listing: LIMIT binds at the crawl_jobs scan, counts ride the page."""

from __future__ import annotations

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.storage.job_store import JobStore
from crawlutron.storage.job_store_accumulators import JobAccumulators
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical, deployment_tier


def _store() -> JobStore:
    return JobStore(":memory:", policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())


def _job_with_history(store: JobStore, visited: int, results: int) -> str:
    """One job carrying ``visited`` pages and ``results`` result rows."""
    job = store.create("http://example.com/", CrawlPolicy())
    loaded = store.load(job.job_id)
    assert loaded is not None
    for page in range(visited):
        loaded.visited.add(canonical(f"http://example.com/page{page}"))
    loaded.results = [
        {"url": f"http://example.com/page{page}", "status": "success"} for page in range(results)
    ]
    store.save(loaded)
    return job.job_id


def test_counts_by_job_is_deleted():
    """``counts_by_job()`` and its whole-table aggregate are removed (#1131)."""
    assert not hasattr(JobAccumulators, "counts_by_job")


def test_list_jobs_applies_limit_at_sql_level():
    """A limited listing returns at most ``limit`` rows, newest first."""
    store = _store()
    try:
        for _ in range(20):
            store.create("http://example.com/", CrawlPolicy())

        page = store.list_jobs(limit=5)
        assert len(page) == 5
        # Newest first: created_at DESC, job_id DESC breaks ties.
        assert all(page[i]["created_at"] >= page[i + 1]["created_at"] for i in range(len(page) - 1))
        # Nothing was crawled, so every count is a real zero (no visited pages,
        # no result rows), not a placeholder.
        assert all(row["visited_size"] == 0 and row["results_count"] == 0 for row in page)
    finally:
        store.close()


def test_listed_rows_report_the_counts_the_single_read_reports():
    """A listed row carries its real counts, never a hard-coded zero (#1194)."""
    store = _store()
    try:
        counted = _job_with_history(store, visited=2, results=1)
        uncounted = store.create("http://example.com/other", CrawlPolicy()).job_id

        by_id = {row["job_id"]: row for row in store.list_jobs()}

        assert (by_id[counted]["visited_size"], by_id[counted]["results_count"]) == (2, 1)
        # Zero because nothing ran, not because nobody counted: the empty job and
        # the seeded one answer through the same source.
        assert (by_id[uncounted]["visited_size"], by_id[uncounted]["results_count"]) == (0, 0)
        for row in by_id.values():
            single = store.status_row(row["job_id"])
            assert single is not None
            assert (row["visited_size"], row["results_count"]) == (
                single["visited_size"],
                single["results_count"],
            )
    finally:
        store.close()


def test_list_of_an_empty_store_is_empty():
    """No rows, no counts: the empty page stays quiet."""
    store = _store()
    try:
        assert store.list_jobs() == []
    finally:
        store.close()


def test_list_jobs_honors_offset():
    """Offset skips rows at the SQL level, page-first."""
    store = _store()
    try:
        ids = [store.create("http://example.com/", CrawlPolicy()).job_id for _ in range(6)]
        first = store.list_jobs(limit=2, offset=0)
        second = store.list_jobs(limit=2, offset=2)
        assert [row["job_id"] for row in first] != [row["job_id"] for row in second]
        assert {row["job_id"] for row in first} | {row["job_id"] for row in second} <= set(ids)
    finally:
        store.close()
