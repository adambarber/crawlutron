"""Async-crawl terminal publication: recovery, refusal and read-door guards."""

from __future__ import annotations

from asyncio import Event
from logging import WARNING
from unittest.mock import patch

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.json_value import JsonValue as JsonPayload
from crawlutron.service import async_crawl_runner
from crawlutron.service.crawl_endpoint_cores import stored_response_payload
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.result_store import CrawlResultStore, PayloadTooLargeError
from crawlutron.storage.safe_db import allow_on_loop
from tests._api_harnesses import admitted_webhook
from tests._job_harnesses import make_job_store
from tests._policy_factories import canonical
from tests._result_builders import engine_result

ROOT = "http://example.com/"
CRAWLER_LOG = "crawlutron.service.async_crawl_runner"


class _RecordingResultStore:
    """A result store that records accepted puts."""

    def __init__(self) -> None:
        self.accepted: list[tuple[str, str]] = []

    async def aput(self, request_id: str, _payload: dict[str, object], *, owner: str = "") -> None:
        self.accepted.append((request_id, owner))


class _RefusingResultStore:
    """A result store whose every put is refused with the configured failure."""

    def __init__(self, refusal: Exception) -> None:
        self.refusal = refusal
        self.attempts = 0

    async def aput(self, _request_id: str, _payload: dict[str, object], *, owner: str = "") -> None:
        self.attempts += 1
        raise self.refusal


def _envelope(request_id: str) -> dict[str, object]:
    """The executor payload one completed single-shot crawl returns."""
    return {
        "request_id": request_id,
        "submitted_count": 1,
        "policy_schema_version": "v-engine",
        "results": [engine_result(ROOT, "rendered")],
    }


async def _run(request_id: str, store, result_store, webhook=None) -> None:
    await async_crawl_runner.run_async_crawl(
        request_id,
        payload=CrawlRequest(urls=[ROOT]),
        webhook_url=webhook,
        crawl_settings=CrawlerSettings.from_mapping({}),
        job_store=store,
        result_store=result_store,
        shutdown_event=Event(),
        url_pairs=[(ROOT, canonical(ROOT))],
    )


async def _published_state(store, request_id: str, caplog):
    row = await store.aload(request_id)
    traces = [record.message for record in caplog.records if record.name == CRAWLER_LOG]
    return row, traces


async def test_a_retired_single_shot_row_is_recovered_to_completed(tmp_path, monkeypatch, caplog):
    """Recovery retiring the row mid-crawl must not drop the finished payload."""
    request_id = "crawl_retired_recovered"
    store = make_job_store(tmp_path)
    with allow_on_loop():
        store.create_single_shot(request_id, ROOT, {}, owner="caller")

    async def retiring_execute(*args, **kwargs):
        with allow_on_loop():
            assert store.retire_orphan_running(request_id, JobStatus.FAILED, now=10**12) is True
        return _envelope(request_id)

    monkeypatch.setattr(async_crawl_runner, "execute_crawl", retiring_execute)
    result_store = _RecordingResultStore()
    try:
        with caplog.at_level(WARNING, logger=CRAWLER_LOG):
            await _run(request_id, store, result_store)
        row, traces = await _published_state(store, request_id, caplog)
        assert row is not None and row.status is JobStatus.COMPLETED, (
            "a retired row with a finished crawl must be recovered to COMPLETED"
        )
        assert row.results, "the recovered row must carry its finished payload"
        assert result_store.accepted == [(request_id, "caller")]
        assert "crawl_completion_recovered_retired_row" in traces
        assert "crawl_completion_cas_lost" not in traces
    finally:
        store.close()


@pytest.mark.parametrize(
    "refusal",
    [
        RuntimeError("result store refused"),
        PayloadTooLargeError("result payload exceeds the result-store cap"),
    ],
    ids=["runtime-error", "payload-too-large"],
)
async def test_a_result_store_refusal_fails_the_job_and_skips_success_publication(
    tmp_path, monkeypatch, caplog, refusal
):
    """A refused result put must not leave COMPLETED or fire a success webhook."""
    request_id = "crawl_result_store_refused"
    store = make_job_store(tmp_path)
    with allow_on_loop():
        store.create_single_shot(request_id, ROOT, {}, owner="caller")

    async def fake_crawl(*args, **kwargs):
        return _envelope(request_id)

    monkeypatch.setattr(async_crawl_runner, "execute_crawl", fake_crawl)
    result_store = _RefusingResultStore(refusal)
    success_payloads: list[dict[str, object]] = []

    async def record_delivery(target, payload):
        success_payloads.append(payload)

    try:
        with patch("crawlutron.service.webhooks.post_webhook_guarded", new=record_delivery):
            with caplog.at_level(WARNING, logger=CRAWLER_LOG):
                await _run(
                    request_id,
                    store,
                    result_store,
                    webhook=admitted_webhook("https://webhook.example.com/cb"),
                )
        row, traces = await _published_state(store, request_id, caplog)
        assert result_store.attempts == 1
        assert row is not None and row.status is JobStatus.FAILED, (
            "a refused result put must fail the job rather than publish COMPLETED"
        )
        assert "result_store_refused" in (row.error or "")
        assert not any(payload.get("success") is True for payload in success_payloads), (
            "a refused result put must never deliver a success webhook"
        )
        assert "crawl_result_store_failed" in traces
        assert "async_crawl_results_write_refused" in traces
        assert "crawl_completion_cas_lost" not in traces
    finally:
        store.close()


@pytest.mark.parametrize("stored_copy", [False, True])
async def test_a_failed_single_shot_job_never_serves_a_success_body(tmp_path, stored_copy):
    """FAILED is terminal but not a success: neither copy may answer 200."""
    request_id = "crawl_failed_read_door"
    store = make_job_store(tmp_path)
    with allow_on_loop():
        store.create_single_shot(request_id, ROOT, {}, owner="caller")
    payload: dict[str, JsonPayload] = {"request_id": request_id, "results": [], "success": True}
    with allow_on_loop():
        assert store.set_status(request_id, JobStatus.RUNNING, expected=JobStatus.PENDING) is True
    job = await store.aload(request_id)
    assert job is not None
    job.results = [payload]
    with allow_on_loop():
        assert store.save(job) is True
        assert (
            store.set_status(request_id, JobStatus.FAILED, expected=JobStatus.RUNNING, error="boom") is True
        )
    result_store = CrawlResultStore(":memory:") if stored_copy else None
    try:
        if result_store is not None:
            await result_store.aput(request_id, payload, owner="caller")
        assert await stored_response_payload(request_id, store, result_store, "caller") is None
    finally:
        if result_store is not None:
            result_store.close()
        store.close()
