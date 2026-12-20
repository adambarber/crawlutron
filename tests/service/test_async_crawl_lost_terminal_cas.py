"""A completed crawl whose terminal CAS loses is traceable, not silent."""

from __future__ import annotations

import logging

from crawlutron.service import async_crawl_runner
from tests._async_crawl_harness import (
    ResultStoreRecorder,
    crawl_store,
    create_single_shot_job,
    finish_as_foreign_runner,
    run_async_crawl_for_test,
)

REQUEST_ID = "crawl_async_terminal_cas_lost"
ROOT = "http://example.com/"
CRAWLER_LOG = "crawlutron.service.async_crawl_runner"


async def test_a_lost_terminal_cas_is_logged_and_stores_no_result(tmp_path, monkeypatch, caplog):
    """Kills a silent terminal-CAS loss: the row and the webhook are the only evidence left.

    The refused results save names itself beside the pinned terminal-CAS trace.
    """
    store = crawl_store(tmp_path)
    create_single_shot_job(store, REQUEST_ID, ROOT)

    async def lapsing_execute(*args, **kwargs):
        await finish_as_foreign_runner(store, REQUEST_ID)
        return {
            "request_id": REQUEST_ID,
            "results": [],
            "submitted_count": 0,
            "policy_schema_version": "v1",
        }

    monkeypatch.setattr(async_crawl_runner, "execute_crawl", lapsing_execute)
    result_store = ResultStoreRecorder()
    try:
        with caplog.at_level(logging.WARNING, logger=CRAWLER_LOG):
            await run_async_crawl_for_test(REQUEST_ID, ROOT, store, result_store)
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
