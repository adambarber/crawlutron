"""A crawl cancelled while queued on the semaphore still fails loudly (#1782).

The claim now precedes the queue, so the shutdown recorder finds a RUNNING row,
writes the terminal FAILED with a real error, and announces it on the webhook.
"""

import asyncio
from unittest.mock import patch

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.service.async_crawl_runner import async_crawl_semaphore, run_async_crawl
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.result_store import CrawlResultStore
from tests._api_harnesses import admitted_webhook


@pytest.fixture(autouse=True)
def _width_one(monkeypatch):
    """Pin the semaphore to width 1 so a held slot keeps the next crawl queued."""
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "1")
    from crawlutron.runtime import process_state

    process_state.reset_all_process_state()
    yield
    process_state.reset_all_process_state()


async def test_a_crawl_cancelled_while_queued_records_its_error_and_fires_the_webhook(job_store, tmp_path):
    """The never-claimed row was the defect: no terminal write, no webhook, error None."""
    request_id = "crawl_cancelled_queued"
    job_store.create_single_shot(request_id, "http://example.com/", {"url": "http://example.com/"})
    deliveries: list[dict[str, object]] = []

    async def recording_webhook(target, payload):
        deliveries.append(payload)

    async def never_runs(*args, **kwargs):
        raise AssertionError("a queued-and-cancelled crawl must never execute")

    slot = async_crawl_semaphore()
    await slot.acquire()
    try:
        with patch("crawlutron.service.async_crawl_runner.execute_crawl", new=never_runs):
            with patch("crawlutron.service.webhooks.post_webhook_guarded", new=recording_webhook):
                runner = asyncio.create_task(
                    run_async_crawl(
                        request_id,
                        CrawlRequest.model_validate({"url": "http://example.com/"}),
                        admitted_webhook("https://webhook.example.com/cb"),
                        CrawlerSettings.from_mapping(),
                        job_store,
                        CrawlResultStore(tmp_path / "results.db"),
                        asyncio.Event(),
                    )
                )
                for _ in range(50):
                    await asyncio.sleep(0.01)
                    if (await job_store.aload(request_id)).status is JobStatus.RUNNING:
                        break
                runner.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(runner, timeout=10)
    finally:
        slot.release()

    job = await job_store.aload(request_id)
    assert job.status is JobStatus.FAILED, "a cancelled queued crawl must leave a terminal FAILED row"
    assert job.error == "cancelled_shutdown", "boot would report failed with error: None"
    assert deliveries, "the cancelled queued crawl must announce itself via the webhook"
