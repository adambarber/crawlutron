"""Shared fixtures for the service-level async-crawl runner suites."""

from __future__ import annotations

import asyncio

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.service import async_crawl_runner
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.safe_db import allow_on_loop
from tests._job_harnesses import make_job_store
from tests._policy_factories import canonical

__all__ = [
    "ResultStoreRecorder",
    "crawl_store",
    "create_single_shot_job",
    "finish_as_foreign_runner",
    "run_async_crawl_for_test",
]


class ResultStoreRecorder:
    """Records what the publisher would have stored."""

    def __init__(self) -> None:
        self.puts: list[tuple[str, dict[str, object], str]] = []

    async def aput(self, request_id: str, payload: dict[str, object], *, owner: str = "") -> None:
        self.puts.append((request_id, payload, owner))


def crawl_store(tmp_path):
    """A job store for one service test, in the shared job-harness shape."""
    return make_job_store(tmp_path)


def create_single_shot_job(store, request_id: str, root_url: str, *, owner: str = "caller"):
    """Create a single-shot row outside the loop thread, as the API door does."""
    with allow_on_loop():
        return store.create_single_shot(request_id, root_url, {}, owner=owner)


async def finish_as_foreign_runner(store, request_id: str) -> None:
    """Take the row to COMPLETED while the crawl is still in flight, as a sibling would."""
    row = await store.aload(request_id)
    assert row is not None and row.claimed_by is not None
    with allow_on_loop():
        assert store.release_job_claim(request_id, row.claimed_by) is True
        assert store.claim_running(request_id, "foreign", now=10.0, claim_seconds=300.0) is True
        assert (
            store.set_status(
                request_id,
                JobStatus.COMPLETED,
                expected=JobStatus.RUNNING,
                claimed_by="foreign",
                require_owner=True,
                clear_claim=True,
            )
            is True
        )


async def run_async_crawl_for_test(request_id: str, root_url: str, store, result_store):
    """Run one async crawl over the passed stores with the standard test shape."""
    return await async_crawl_runner.run_async_crawl(
        request_id,
        CrawlRequest(urls=[root_url]),
        None,
        CrawlerSettings.from_mapping({}),
        store,
        result_store,
        asyncio.Event(),
        url_pairs=[(root_url, canonical(root_url))],
    )
