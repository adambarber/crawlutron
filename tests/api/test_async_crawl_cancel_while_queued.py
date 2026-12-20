"""A crawl cancelled while queued on the semaphore still fails loudly (#1782).

The claim now precedes the queue, so the shutdown recorder finds a RUNNING row,
writes the terminal FAILED with a real error, and announces it on the webhook.
"""

import asyncio

import pytest

from crawlutron.service.async_crawl_runner import async_crawl_semaphore
from crawlutron.storage.job_store import JobStatus
from tests._api_harnesses import (
    admitted_webhook,
    crawl_result_store,
    never_runs_crawl,
    patched_async_crawl,
    run_async_crawl_once,
    webhook_recorder,
)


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
    deliveries, recording_webhook = webhook_recorder()

    slot = async_crawl_semaphore()
    await slot.acquire()
    try:
        with patched_async_crawl(never_runs_crawl, recording_webhook):
            runner = asyncio.create_task(
                run_async_crawl_once(
                    request_id,
                    admitted_webhook("https://webhook.example.com/cb"),
                    job_store,
                    crawl_result_store(tmp_path),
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
