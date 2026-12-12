"""The webhook-crawl semaphore holds the crawl only.

Claim precedes queueing (#1782); delivery is post-release (#463).
"""

import asyncio
from unittest.mock import patch

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.service.async_crawl_runner import run_async_crawl
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.result_store import CrawlResultStore
from tests._api_harnesses import admitted_webhook
from tests._api_harnesses import run_with_webhook as _run_with_webhook


def _quick_crawl_result(request_id: str) -> dict[str, object]:
    """The canned executor payload the semaphore tests crawl with."""
    return {
        "results": [],
        "request_id": request_id,
        "submitted_count": 0,
        "policy_schema_version": "",
    }


def _seed_single_shot(store, request_id: str) -> None:
    """Seed one single-shot row the semaphore tests crawl against."""
    store.create_single_shot(request_id, "http://example.com/", {"url": "http://example.com/"})


@pytest.fixture(autouse=True)
def _width_one(monkeypatch):
    """Pin the semaphore to width 1 so one held slot blocks the next crawl."""
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "1")
    from crawlutron.runtime import process_state

    process_state.reset_all_process_state()
    yield
    process_state.reset_all_process_state()


class TestSemaphoreHoldsTheCrawlOnly:
    """One placement contract: acquire, claim, crawl, release, then deliver."""

    async def test_a_queued_job_does_not_crawl_until_the_slot_frees(self, job_store, tmp_path):
        """The held slot keeps the queued crawl from executing (#462/#1782)."""
        from crawlutron.service.async_crawl_runner import async_crawl_semaphore

        request_id = "crawl_queued_pending"
        _seed_single_shot(job_store, request_id)
        executed: list[str] = []

        async def quick_crawl(*args, **kwargs):
            executed.append(request_id)
            return _quick_crawl_result(request_id)

        slot = async_crawl_semaphore()
        await slot.acquire()
        try:
            runner = asyncio.create_task(
                _run_with_webhook(
                    request_id, quick_crawl, None, job_store, CrawlResultStore(tmp_path / "r.db")
                )
            )
            for _ in range(50):
                await asyncio.sleep(0.01)
                assert executed == [], "a queued job crawled while another crawl held the only slot"
        finally:
            slot.release()
        async with asyncio.timeout(10):
            await runner
        assert executed == [request_id], "the queued crawl never ran after the slot freed"

    async def test_the_webhook_delivery_runs_outside_the_crawl_semaphore(self, job_store, tmp_path):
        """A retrying webhook must not hold the crawl slot (#463)."""
        from crawlutron.service.async_crawl_runner import async_crawl_semaphore

        request_id = "crawl_delivery_outside"
        _seed_single_shot(job_store, request_id)

        async def quick_crawl(*args, **kwargs):
            return _quick_crawl_result(request_id)

        # Record, don't raise: run_async_crawl's error branch swallows anything delivery
        # raises, so an in-watcher assert would never surface.
        delivery_seen_inside = True

        async def watching_delivery(target, payload):
            nonlocal delivery_seen_inside
            delivery_seen_inside = async_crawl_semaphore().locked()

        with patch("crawlutron.service.async_crawl_runner.execute_crawl", new=quick_crawl):
            with patch("crawlutron.service.webhooks.post_webhook_guarded", new=watching_delivery):
                await run_async_crawl(
                    request_id,
                    CrawlRequest.model_validate({"url": "http://example.com/"}),
                    admitted_webhook("https://webhook.example.com/cb"),
                    CrawlerSettings.from_mapping(),
                    job_store,
                    CrawlResultStore(tmp_path / "results.db"),
                    asyncio.Event(),
                )

        assert (await job_store.aload(request_id)).status == JobStatus.COMPLETED, "delivery never ran"
        assert not delivery_seen_inside, "the webhook was delivered while still holding the crawl semaphore"

    @pytest.mark.parametrize("with_webhook", [False, True])
    async def test_a_shutdown_cancelled_crawl_is_terminalized_failed(self, job_store, tmp_path, with_webhook):
        """Mid-flight cancel writes the RUNNING->FAILED terminal, then re-raises.

        Since 3.11 CancelledError is a BaseException, an uninstrumented handler leaves the
        row RUNNING with no webhook; an admitted webhook learns the cancelled FAILED (#758).
        """

        request_id = "crawl_cancelled_shutdown"
        _seed_single_shot(job_store, request_id)

        started = asyncio.Event()
        release = asyncio.Event()
        deliveries: list[dict[str, object]] = []

        async def mid_flight_crawl(*args, **kwargs):
            started.set()
            await release.wait()  # deterministic mid-flight point inside the semaphore block
            return _quick_crawl_result(request_id)

        async def recording_webhook(target, payload):
            deliveries.append(payload)

        target = admitted_webhook("https://webhook.example.com/cb") if with_webhook else None

        with patch("crawlutron.service.async_crawl_runner.execute_crawl", new=mid_flight_crawl):
            with patch("crawlutron.service.webhooks.post_webhook_guarded", new=recording_webhook):
                runner = asyncio.create_task(
                    run_async_crawl(
                        request_id,
                        CrawlRequest.model_validate({"url": "http://example.com/"}),
                        target,
                        CrawlerSettings.from_mapping(),
                        job_store,
                        CrawlResultStore(tmp_path / "results.db"),
                        asyncio.Event(),
                    )
                )
                try:
                    await asyncio.wait_for(started.wait(), timeout=10)
                    runner.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await runner
                finally:
                    release.set()

        job = await job_store.aload(request_id)
        assert job.status == JobStatus.FAILED, "a cancelled crawl must leave a terminal FAILED write"
        assert job.error == "cancelled_shutdown"
        if with_webhook:
            assert deliveries, "the cancelled FAILED terminal must announce itself via the webhook"


class _WaitRecorder:
    """The real slot behind a one-pass gate, recording each acquire attempt."""

    def __init__(self, inner: asyncio.Semaphore) -> None:
        self._inner = inner
        self.attempts = 0
        self.gate = asyncio.Event()

    async def acquire(self) -> bool:
        self.attempts += 1
        await self.gate.wait()
        return await self._inner.acquire()

    def release(self) -> None:
        self._inner.release()


class TestTheQueueWaitIsBounded:
    """#761: a waiter past its bound is refused, never parked forever."""

    async def test_a_queued_crawl_past_its_wait_bound_fails_terminally(self, job_store, tmp_path):
        """The bound is the crawl's own budget; past it the row is FAILED, not RUNNING forever."""
        from crawlutron.service.async_crawl_runner import async_crawl_semaphore

        request_id = "crawl_queue_bounded"
        _seed_single_shot(job_store, request_id)
        deliveries: list[dict[str, object]] = []

        async def recording_webhook(target, payload):
            deliveries.append(payload)

        async def never_runs(*args, **kwargs):
            raise AssertionError("a crawl that never got a slot must never execute")

        payload = CrawlRequest.model_validate(
            {"url": "http://example.com/", "policy": {"limits": {"total_url_budget_seconds": 0.1}}}
        )
        slot = async_crawl_semaphore()
        await slot.acquire()
        results = CrawlResultStore(tmp_path / "results.db")
        try:
            with patch("crawlutron.service.async_crawl_runner.execute_crawl", new=never_runs):
                with patch("crawlutron.service.webhooks.post_webhook_guarded", new=recording_webhook):
                    async with asyncio.timeout(10):
                        await run_async_crawl(
                            request_id,
                            payload,
                            admitted_webhook("https://webhook.example.com/cb"),
                            CrawlerSettings.from_mapping(),
                            job_store,
                            results,
                            asyncio.Event(),
                        )
        finally:
            slot.release()
            results.close()

        job = await job_store.aload(request_id)
        assert job.status == JobStatus.FAILED, "a waiter past its bound must leave a terminal FAILED row"
        assert "crawl_queue_wait_exceeded" in (job.error or ""), job.error
        assert deliveries, "the bounded waiter must announce its failure via the webhook"
        assert not slot.locked(), "the timed-out acquire leaked a permit"

    async def test_a_queued_crawl_that_gets_a_slot_within_the_bound_still_runs(
        self, job_store, tmp_path, monkeypatch
    ):
        """The bound is a ceiling, not a deadline: an ordinary queue wait still completes."""
        from crawlutron.service import async_crawl_runner

        request_id = "crawl_queue_admitted"
        _seed_single_shot(job_store, request_id)
        recorder = _WaitRecorder(async_crawl_runner.async_crawl_semaphore())
        monkeypatch.setattr(async_crawl_runner, "async_crawl_semaphore", lambda _settings=None: recorder)

        async def quick_crawl(*args, **kwargs):
            return _quick_crawl_result(request_id)

        results = CrawlResultStore(tmp_path / "results.db")
        try:
            with patch("crawlutron.service.async_crawl_runner.execute_crawl", new=quick_crawl):
                # Open the gate one loop pass in: the acquire genuinely waits, then proceeds.
                asyncio.get_running_loop().call_soon(recorder.gate.set)
                async with asyncio.timeout(10):
                    await run_async_crawl(
                        request_id,
                        CrawlRequest.model_validate({"url": "http://example.com/"}),
                        None,
                        CrawlerSettings.from_mapping(),
                        job_store,
                        results,
                        asyncio.Event(),
                    )
        finally:
            results.close()

        assert recorder.attempts == 1
        assert (await job_store.aload(request_id)).status == JobStatus.COMPLETED

    async def test_the_bound_gates_the_wait_not_the_crawl_holding_the_slot(
        self, job_store, tmp_path, monkeypatch
    ):
        """Once admitted, the crawl may outlast the queue budget: only the wait is bounded."""
        from crawlutron.service import async_crawl_runner

        request_id = "crawl_outlives_queue_budget"
        _seed_single_shot(job_store, request_id)
        monkeypatch.setattr(async_crawl_runner, "job_batch_timeout_seconds", lambda payload: 0.0)

        async def yielding_crawl(*args, **kwargs):
            for _ in range(3):
                await asyncio.sleep(0)
            return _quick_crawl_result(request_id)

        results = CrawlResultStore(tmp_path / "results.db")
        try:
            with patch("crawlutron.service.async_crawl_runner.execute_crawl", new=yielding_crawl):
                async with asyncio.timeout(10):
                    await run_async_crawl(
                        request_id,
                        CrawlRequest.model_validate({"url": "http://example.com/"}),
                        None,
                        CrawlerSettings.from_mapping(),
                        job_store,
                        results,
                        asyncio.Event(),
                    )
        finally:
            results.close()

        assert (await job_store.aload(request_id)).status == JobStatus.COMPLETED
