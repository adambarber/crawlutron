"""A completed crawl whose terminal CAS loses is traceable, not silent."""

from __future__ import annotations

import asyncio
import logging

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.service import async_crawl_runner
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.safe_db import allow_on_loop
from tests._job_harnesses import make_job_store
from tests._policy_factories import canonical

REQUEST_ID = "crawl_async_terminal_cas_lost"
ROOT = "http://example.com/"
CRAWLER_LOG = "crawlutron.service.async_crawl_runner"


class _ResultStore:
    """Records what the publisher would have stored."""

    def __init__(self) -> None:
        self.puts: list[tuple[str, dict[str, object], str]] = []

    async def aput(self, request_id: str, payload: dict[str, object], *, owner: str = "") -> None:
        self.puts.append((request_id, payload, owner))


async def _finish_as_a_sibling_runner(store) -> None:
    """Take the row to COMPLETED while the crawl is still in flight, as a second runner would."""
    row = await store.aload(REQUEST_ID)
    assert row is not None and row.claimed_by is not None
    with allow_on_loop():
        assert store.release_job_claim(REQUEST_ID, row.claimed_by) is True
        assert store.claim_running(REQUEST_ID, "foreign", now=10.0, claim_seconds=300.0) is True
        assert (
            store.set_status(
                REQUEST_ID,
                JobStatus.COMPLETED,
                expected=JobStatus.RUNNING,
                claimed_by="foreign",
                require_owner=True,
                clear_claim=True,
            )
            is True
        )


async def test_a_lost_terminal_cas_is_logged_and_stores_no_result(tmp_path, monkeypatch, caplog):
    """Kills a silent terminal-CAS loss: the row and the webhook are the only evidence left.

    The refused results save names itself beside the pinned terminal-CAS trace.
    """
    store = make_job_store(tmp_path)
    with allow_on_loop():
        store.create_single_shot(REQUEST_ID, ROOT, {}, owner="caller")

    async def lapsing_execute(*args, **kwargs):
        await _finish_as_a_sibling_runner(store)
        return {
            "request_id": REQUEST_ID,
            "results": [],
            "submitted_count": 0,
            "policy_schema_version": "v1",
        }

    monkeypatch.setattr(async_crawl_runner, "execute_crawl", lapsing_execute)
    result_store = _ResultStore()
    try:
        with caplog.at_level(logging.WARNING, logger=CRAWLER_LOG):
            await async_crawl_runner.run_async_crawl(
                REQUEST_ID,
                CrawlRequest(urls=[ROOT]),
                None,
                CrawlerSettings.from_mapping({}),
                store,
                result_store,
                asyncio.Event(),
                url_pairs=[(ROOT, canonical(ROOT))],
            )
        traces = [r.message for r in caplog.records if r.name == CRAWLER_LOG]
        assert "crawl_completion_cas_lost" in traces, "a lost terminal CAS must leave a trace"
        assert "async_crawl_results_write_refused" in traces, (
            "the refused results save must name itself, not only fail the later CAS"
        )
        lost = next(r for r in caplog.records if r.message == "crawl_completion_cas_lost")
        assert lost.reason == "row_status_completed", (
            "the lost trace must name the row as a finished foreign row, not a retired row"
        )
        assert result_store.puts == [], "a lost claim must never store the payload"
    finally:
        store.close()
