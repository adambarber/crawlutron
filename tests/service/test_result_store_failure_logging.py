"""A store-failure log names the exception TYPE, never an owner id (#961).

Both crawl tails fail open on a store error. Without the type, a cross-owner
collision reads exactly like a transient DB error in the logs.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import patch

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.result_record import ProducerEnvelope
from crawlutron.service.async_crawl_runner import run_async_crawl
from crawlutron.service.errors import DomainError
from crawlutron.service.main_helpers import crawl_tail
from crawlutron.storage.result_store import CrawlResultStore
from tests._result_builders import engine_result

OWNER_ALPHA = "owner-alpha-sentinel"
OWNER_BETA = "owner-beta-sentinel"
URL = "https://example.com/a"
MESSAGE = "crawl_result_store_failed"


def _envelope(request_id: str) -> ProducerEnvelope:
    return {
        "request_id": request_id,
        "submitted_count": 1,
        "policy_schema_version": "v-engine",
        "results": [engine_result(URL, "rendered")],
    }


async def _colliding_store(request_id: str) -> CrawlResultStore:
    """A real store already holding ``request_id`` for a different owner."""
    store = CrawlResultStore(":memory:")
    await store.aput(request_id, {"results": []}, owner=OWNER_BETA)
    return store


def _failure_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.getMessage() == MESSAGE]


def _assert_type_only(record: logging.LogRecord) -> None:
    fields = " ".join(str(value) for value in vars(record).values())
    assert record.__dict__["error_type"] == "ResultOwnerCollisionError"
    assert record.exc_info is None
    assert OWNER_ALPHA not in fields
    assert OWNER_BETA not in fields


async def test_crawl_tail_logs_the_store_failure_type_and_refuses(caplog: pytest.LogCaptureFixture) -> None:
    """The synchronous tail's refusal names the collision type and raises a typed 507."""
    store = await _colliding_store("crawl_tail")
    try:
        with caplog.at_level(logging.WARNING, logger="crawlutron.service.main_helpers"):
            with pytest.raises(DomainError) as raised:
                await crawl_tail(
                    _envelope("crawl_tail"),
                    0.0,
                    event="crawl_request_completed",
                    logger=logging.getLogger("crawlutron.service.main_helpers"),
                    owner=OWNER_ALPHA,
                    result_store=store,
                )
    finally:
        store.close()

    assert raised.value.status == 507
    assert raised.value.code == "result_store_refused"
    records = _failure_records(caplog)
    assert records
    _assert_type_only(records[0])


async def test_async_runner_logs_the_store_failure_type(job_store, caplog: pytest.LogCaptureFixture) -> None:
    """The async publish path's fail-open warning distinguishes the same case."""
    request_id = "crawl_async"
    job_store.create_single_shot(request_id, URL, {"url": URL})
    store = await _colliding_store(request_id)

    async def fake_crawl(*args, **kwargs):
        return _envelope(request_id)

    try:
        with patch("crawlutron.service.async_crawl_runner.execute_crawl", new=fake_crawl):
            with caplog.at_level(logging.WARNING, logger="crawlutron.service.async_crawl_runner"):
                await run_async_crawl(
                    request_id,
                    CrawlRequest.model_validate({"url": URL}),
                    None,
                    CrawlerSettings.from_mapping({}),
                    job_store,
                    store,
                    asyncio.Event(),
                )
    finally:
        store.close()

    records = _failure_records(caplog)
    assert records
    _assert_type_only(records[0])
