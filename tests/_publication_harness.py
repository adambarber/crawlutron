"""Shared async-publication harness: envelopes, retirement executes, and runner drive."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import crawlutron.models.crawl_request as crawl_request
from crawlutron.config import settings
from crawlutron.service import async_crawl_runner
from crawlutron.storage import job_store, safe_db
from tests._job_harnesses import make_job_store
from tests._policy_factories import canonical
from tests._result_builders import engine_result

ROOT = "http://example.com/"


def envelope(
    request_id: str,
    *,
    results: list[object] | None = None,
    delivery_failures: list[int] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "request_id": request_id,
        "submitted_count": 1,
        "policy_schema_version": "v-engine",
        "results": results if results is not None else [engine_result(ROOT, "rendered")],
    }
    if delivery_failures is not None:
        payload["delivery_failures"] = delivery_failures
    return payload


def static_execute(payload: dict[str, object]):
    async def execute(*_args, **_kwargs):
        return payload

    return execute


def retiring_execute(store, request_id: str):
    async def execute(*_args, **_kwargs):
        with safe_db.allow_on_loop():
            retired = store.retire_orphan_running(request_id, job_store.JobStatus.FAILED, now=10**12)
        if not retired:
            raise AssertionError("retirement did not land")
        return envelope(request_id)

    return execute


async def run_async_crawl(request_id: str, store, result_store, *, execute=None, webhook=None) -> None:
    async def drive() -> None:
        await async_crawl_runner.run_async_crawl(
            request_id=request_id,
            payload=crawl_request.CrawlRequest(urls=[ROOT]),
            webhook_url=webhook,
            crawl_settings=settings.CrawlerSettings.from_mapping({}),
            job_store=store,
            result_store=result_store,
            shutdown_event=asyncio.Event(),
            url_pairs=[(ROOT, canonical(ROOT))],
        )

    if execute is None:
        await drive()
    else:
        with patch.object(async_crawl_runner, "execute_crawl", execute):
            await drive()


async def assert_failed_row(store, request_id: str, result_store=None):
    row = await store.aload(request_id)
    assert row is not None and row.status is job_store.JobStatus.FAILED
    assert "result_store_refused" in (row.error or "")
    if result_store is not None:
        assert await result_store.aget(request_id) is None
    return row


def single_shot_store(tmp_path, request_id: str):
    store = make_job_store(tmp_path)
    with safe_db.allow_on_loop():
        store.create_single_shot(request_id, ROOT, {}, owner="caller")
    return store


class _StagedStore:
    """Base for test doubles that record staged puts; shares the staging triple
    so jscpd sees it declared once instead of per test module."""

    async def aput_staged(
        self, request_id: str, _payload: dict[str, object], *, owner: str = "", claim_token: str = ""
    ) -> None:
        return None

    async def apromote_staged(self, request_id: str, *, owner: str = "", claim_token: str = "") -> bool:
        return True

    async def adiscard_staged(self, request_id: str, *, claim_token: str = "") -> bool:
        return True
