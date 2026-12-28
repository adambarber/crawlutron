"""A completed crawl whose terminal CAS loses is traceable, not silent."""

from __future__ import annotations

import asyncio
import logging

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.service import async_crawl_runner
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.result_store import CrawlResultStore
from crawlutron.storage.safe_db import allow_on_loop
from tests._async_crawl_harness import crawl_store, create_single_shot_job
from tests._policy_factories import canonical

REQUEST_ID = "crawl_async_terminal_cas_lost"
ROOT = "http://example.com/"
CRAWLER_LOG = "crawlutron.service.async_crawl_runner"
FOREIGN_TOKEN = "foreign-runner-token"


def _foreign_reclaim_execute(store, request_id: str):
    """The execute_crawl re-claims the row as a foreign runner mid-crawl, so our
    claim is genuinely lost (not a storage hiccup)."""

    async def execute(*args, **kwargs):
        job = await store.aload(request_id)
        current_token = job.claimed_by if job is not None else None
        with allow_on_loop():
            if current_token is not None:
                store.release_job_claim(request_id, current_token)
            store.claim_running(request_id, FOREIGN_TOKEN, now=10.0, claim_seconds=300.0)
        return {
            "request_id": request_id,
            "results": [],
            "submitted_count": 0,
            "policy_schema_version": "v1",
        }

    return execute


async def test_a_lost_claim_aborts_before_publish_and_stores_nothing(tmp_path, monkeypatch, caplog):
    """A genuinely lost claim aborts before the terminal CAS: no silent COMPLETED,
    no stored result, and the loss is traced by name (keeper abort or CAS fencing).
    """
    store = crawl_store(tmp_path)
    create_single_shot_job(store, REQUEST_ID, ROOT)
    monkeypatch.setattr(async_crawl_runner, "execute_crawl", _foreign_reclaim_execute(store, REQUEST_ID))
    result_store = CrawlResultStore(tmp_path / "results.db")
    try:
        with caplog.at_level(logging.WARNING, logger=CRAWLER_LOG):
            await async_crawl_runner.run_async_crawl(
                REQUEST_ID,
                CrawlRequest.model_validate({"urls": [ROOT]}),
                None,
                CrawlerSettings.from_mapping({}),
                store,
                result_store,
                asyncio.Event(),
                url_pairs=[(ROOT, canonical(ROOT))],
            )
        traces = [r.message for r in caplog.records if r.name == CRAWLER_LOG]
        # The loss must be traced either by the keeper abort or by CAS fencing.
        loss_traces = [t for t in traces if t in {"async_crawl_lease_lost", "crawl_completion_cas_lost"}]
        assert loss_traces, f"no loss trace in {traces}"
        assert await result_store.aget(REQUEST_ID) is None, "a lost claim must never store the payload"
        reloaded = await store.aload(REQUEST_ID)
        assert reloaded is not None and reloaded.status is JobStatus.RUNNING, (
            "the row stays RUNNING (foreign), never completed by a lost claim"
        )
        assert reloaded.claimed_by == FOREIGN_TOKEN, "the foreign runner now owns the row"
    finally:
        store.close()
        result_store.close()
