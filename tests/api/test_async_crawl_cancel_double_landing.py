"""A second cancellation mid-write must not abandon the FAILED terminal write.

#1642: the cancel handler awaited its writes bare, so a second delivery escaped
and the row never terminalized. The status write is shielded; the webhook is not.
"""

from __future__ import annotations

import asyncio

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.service import async_crawl_runner
from crawlutron.service.async_crawl_runner import run_async_crawl
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.result_store import CrawlResultStore
from tests._clocks import HANG_GUARD_SECONDS, await_signalled

_REQUEST_ID = "crawl_cancelled_twice"


def _blocked_engine(started: asyncio.Event):
    """An engine that parks mid-flight so the cancel lands inside the run."""

    async def never_finishes(*args, **kwargs) -> None:
        started.set()
        await asyncio.Event().wait()

    return never_finishes


async def test_a_second_cancellation_still_lands_the_failed_write(job_store, tmp_path, monkeypatch):
    """Two cancellations: the first starts the write, the second must not kill it."""
    job_store.create_single_shot(_REQUEST_ID, "http://example.com/", {"url": "http://example.com/"})
    started = asyncio.Event()
    writing = asyncio.Event()
    write_done = asyncio.Event()
    release = asyncio.Event()
    real_terminal_write = async_crawl_runner.arecord_terminal_failure

    async def slow_terminal_write(store, job_id, error, *, claimed_by=None):
        writing.set()
        await release.wait()
        try:
            return await real_terminal_write(store, job_id, error, claimed_by=claimed_by)
        finally:
            write_done.set()

    monkeypatch.setattr(async_crawl_runner, "execute_crawl", _blocked_engine(started))
    monkeypatch.setattr(async_crawl_runner, "arecord_terminal_failure", slow_terminal_write)

    runner = asyncio.create_task(
        run_async_crawl(
            _REQUEST_ID,
            CrawlRequest.model_validate({"url": "http://example.com/"}),
            None,
            CrawlerSettings.from_mapping(),
            job_store,
            CrawlResultStore(tmp_path / "results.db"),
            asyncio.Event(),
        )
    )
    try:
        await await_signalled(started, "the crawl reached the engine seam, so the row is claimed RUNNING")
        runner.cancel()
        await await_signalled(writing, "the cancel path reached its terminal write")
        runner.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(runner, timeout=HANG_GUARD_SECONDS)
        await await_signalled(write_done, "the shielded terminal write landed after the second cancel")
    finally:
        release.set()

    row = await job_store.aload(_REQUEST_ID)
    assert row is not None and row.status is JobStatus.FAILED, (
        "a second cancellation abandoned the FAILED terminal write, leaving the row "
        f"{row.status if row else None}"
    )
    assert row.error == "cancelled_shutdown"


async def test_a_shielded_write_that_fails_later_is_named(job_store, tmp_path, monkeypatch, caplog):
    """A shielded write that fails after the shield arms must be named, never unretrieved."""
    job_store.create_single_shot(_REQUEST_ID, "http://example.com/", {"url": "http://example.com/"})
    started = asyncio.Event()
    writing = asyncio.Event()
    release = asyncio.Event()

    async def write_then_fail(store, job_id, error, *, claimed_by=None):
        writing.set()
        await release.wait()
        raise RuntimeError("storage went away after the shield was armed")

    monkeypatch.setattr(async_crawl_runner, "execute_crawl", _blocked_engine(started))
    monkeypatch.setattr(async_crawl_runner, "arecord_terminal_failure", write_then_fail)
    runner = asyncio.create_task(
        run_async_crawl(
            _REQUEST_ID,
            CrawlRequest.model_validate({"url": "http://example.com/"}),
            None,
            CrawlerSettings.from_mapping(),
            job_store,
            CrawlResultStore(tmp_path / "results.db"),
            asyncio.Event(),
        )
    )
    try:
        await await_signalled(started, "the crawl reached the engine seam")
        runner.cancel()
        await await_signalled(writing, "the cancel path reached its terminal write")
        runner.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(runner, timeout=HANG_GUARD_SECONDS)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    finally:
        release.set()
    assert any("async_crawl_terminal_write_lost" in record.message for record in caplog.records), (
        "a shielded write that failed after the shield armed was never named"
    )
