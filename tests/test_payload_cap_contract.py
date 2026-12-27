"""One page contract across spill retention, result retention and failure paths."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from typing import cast
from unittest.mock import patch

import pytest

from crawlutron.admission.policy import read_policy
from crawlutron.models.result_record import ProducerEnvelope
from crawlutron.orchestration.admission_stall import spill_payload_cap, spill_result
from crawlutron.service.crawl_endpoint_cores import stored_response_payload
from crawlutron.service.errors import DomainError
from crawlutron.service.main_helpers import crawl_tail
from crawlutron.service.response_shaping import EnvelopeOptions, abuild_unified_crawl_response
from crawlutron.service.unified_shaping import build_unified_result
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.result_store import (
    CrawlResultStore,
    CrawlSpillStore,
    PayloadTooLargeError,
)
from crawlutron.storage.safe_db import WriteRejected
from crawlutron.transport.content_cache_key import effective_max_content_length
from crawlutron.vocabulary.limits import DEFAULT_EXTRACTION_MAX_MARKDOWN
from crawlutron_sdk.models import CrawlResponse
from tests._crawl_runners import crawled_results
from tests._policy_factories import UNRESTRICTED_HOST_POLICY
from tests._publication_harness import (
    ROOT,
    _StagedStore,
)
from tests._publication_harness import (
    assert_failed_row as _assert_failed_row,
)
from tests._publication_harness import (
    envelope as _envelope,
)
from tests._publication_harness import (
    retiring_execute as _retiring_execute,
)
from tests._publication_harness import (
    run_async_crawl as _run_async_crawl,
)
from tests._publication_harness import (
    single_shot_store as _single_shot_store,
)
from tests._publication_harness import (
    static_execute as _static_execute,
)
from tests._result_builders import engine_result


class _RecordingStore(_StagedStore):
    def __init__(self, *, events: list[str] | None = None, captured: list[dict[str, object]] | None = None):
        self.events = events
        self.captured = captured

    async def aput_staged(
        self, request_id: str, payload: dict[str, object], *, owner: str = "", claim_token: str = ""
    ) -> None:
        if self.events is not None:
            self.events.append(f"put:{request_id}:{owner}")
        if self.captured is not None:
            self.captured.append(dict(payload))


class _RefusingStore:
    async def aput(self, *_args, **_kwargs) -> None:
        raise PayloadTooLargeError("response past the retention budget")

    async def aput_staged(self, *_args, **_kwargs) -> None:
        raise PayloadTooLargeError("response past the retention budget")


def _execute_for(store, request_id: str, retire: bool):
    if retire:
        return _retiring_execute(store, request_id)
    return _static_execute(_envelope(request_id))


def test_payload_too_large_is_a_write_rejection_not_a_value_error():
    assert issubclass(PayloadTooLargeError, WriteRejected)
    assert not issubclass(PayloadTooLargeError, ValueError)


def test_spill_cap_scales_with_the_effective_page_contract():
    policy = read_policy({"limits": {"max_content_length_bytes": 5 * 1024 * 1024}})
    default_cap = spill_payload_cap(policy, global_concurrency=1)
    assert default_cap > effective_max_content_length(policy.limits, global_concurrency=1)
    assert default_cap > 4 * 1024 * 1024

    markdown_policy = read_policy(
        {
            "limits": {"max_content_length_bytes": 5 * 1024 * 1024},
            "browser_profile": {"include_markdown": True},
        }
    )
    assert spill_payload_cap(markdown_policy, global_concurrency=1) >= (
        default_cap + DEFAULT_EXTRACTION_MAX_MARKDOWN
    )

    stripped_policy = read_policy(
        {
            "limits": {"max_content_length_bytes": 5 * 1024 * 1024},
            "browser_profile": {"include_html": False, "include_text": False},
        }
    )
    assert spill_payload_cap(stripped_policy, global_concurrency=1) < default_cap


async def test_a_page_between_4_mib_and_the_page_contract_spills_and_replays(tmp_path):
    body = "x" * (4 * 1024 * 1024 + 4096)
    result = engine_result("https://example.test/large", "rendered", html=body, text="small")
    spill_store = CrawlSpillStore(tmp_path / "spills.db")
    try:
        policy = read_policy({"limits": {"max_content_length_bytes": 5 * 1024 * 1024}})
        await spill_result(
            spill_store,
            "r-large",
            0,
            result,
            include_html=True,
            include_text=True,
            max_payload_bytes=spill_payload_cap(policy, global_concurrency=1),
        )
        loaded = await spill_store.aload_ordered("r-large", policy=UNRESTRICTED_HOST_POLICY)
        assert loaded[0].html == body
    finally:
        spill_store.close()

    result_store = CrawlResultStore(tmp_path / "results.db")
    try:
        response = await abuild_unified_crawl_response(
            [result],
            options=EnvelopeOptions(request_id="r-large"),
            adapt=build_unified_result,
        )
        payload = response.model_dump()
        await result_store.aput("r-large", payload)
        assert await result_store.aget("r-large") == payload
        with closing(sqlite3.connect(tmp_path / "results.db")) as conn:
            chunks = conn.execute(
                "SELECT COUNT(*), MAX(LENGTH(payload)) FROM result_chunks WHERE request_id = ?",
                ("r-large",),
            ).fetchone()
        assert chunks[0] > 1
        assert chunks[1] <= 256 * 1024
    finally:
        result_store.close()


class _OversizeSpill(CrawlSpillStore):
    def put(self, request_id, sequence, result, *, max_payload_bytes=None):
        if result.html is not None:
            raise PayloadTooLargeError("page html past the spill cap")
        super().put(request_id, sequence, result, max_payload_bytes=max_payload_bytes)


@pytest.mark.parametrize("max_depth", [0, 1], ids=["nonrecursive", "recursive"])
async def test_oversize_spill_refusal_becomes_named_failed_result(tmp_path, max_depth):
    store = _OversizeSpill(tmp_path / f"spill-{max_depth}.db")
    try:
        out = await crawled_results(
            {"/": (200, "<html>root</html>", "text/html")},
            limits={"max_depth": max_depth, "max_pages": 1},
            spill_store=store,
        )
    finally:
        store.close()
    assert out["submitted_count"] == 1
    assert len(out["results"]) == 1
    result = out["results"][0]
    assert result.classification == "payload_too_large"
    assert result.status == "failed"
    assert "delivery_failures" not in out


async def test_pre_dispatch_spill_failure_is_recorded_not_dropped(tmp_path, monkeypatch):
    real_put = CrawlSpillStore.put

    def failing_put(self, request_id, sequence, result, *, max_payload_bytes=None):
        if sequence == 0:
            raise OSError("spill sink full")
        return real_put(self, request_id, sequence, result, max_payload_bytes=max_payload_bytes)

    monkeypatch.setattr(CrawlSpillStore, "put", failing_put)
    store = CrawlSpillStore(tmp_path / "spills.db")
    try:
        out = await crawled_results(
            {
                "/robots.txt": (200, "User-agent: *\nDisallow: /seed\n", "text/plain"),
                "/seed": (200, "<html>seed</html>", "text/html"),
            },
            url="http://example.com/seed",
            limits={"max_depth": 0, "respect_robots": True},
            spill_store=store,
        )
    finally:
        store.close()
    assert out["submitted_count"] == 1
    assert out["results"] == []
    assert out["delivery_failures"] == [0]
    response = await abuild_unified_crawl_response(
        out["results"],
        options=EnvelopeOptions(
            request_id=out["request_id"],
            submitted_count=out["submitted_count"],
            policy_schema_version=out["policy_schema_version"],
            delivery_failures=out["delivery_failures"],
        ),
        adapt=build_unified_result,
    )
    assert response.success is False
    assert response.delivery_failures == [0]
    assert CrawlResponse.model_validate(response.model_dump()).delivery_failures == [0]


async def test_sync_tail_store_failure_raises_typed_507_refusal():
    envelope = _envelope("crawl_refused")
    with pytest.raises(DomainError) as raised:
        await crawl_tail(
            cast("ProducerEnvelope", envelope),
            0.0,
            event="crawl_request_completed",
            logger=logging.getLogger("crawlutron.service.main_helpers"),
            result_store=cast("CrawlResultStore", _RefusingStore()),
        )
    assert (raised.value.status, raised.value.code) == (507, "result_too_large")


async def test_non_json_output_format_fails_closed_on_delivery_failures(async_client):
    envelope = _envelope("crawl_partial", results=[], delivery_failures=[0])
    with patch("crawlutron_rest.api.crawl_endpoint.execute_crawl", _static_execute(envelope)):
        response = await async_client.post(
            "/v1/crawl",
            json={
                "url": ROOT,
                "output_format": "markdown",
                "policy": {"strategies": ["HTTP_DECLARED_CRAWLER"]},
            },
        )
    assert response.status_code == 507
    assert response.json()["code"] == "result_store_refused"


async def _ordered_publication_setup(tmp_path, monkeypatch, request_id: str):
    store = _single_shot_store(tmp_path, request_id)
    events: list[str] = []
    real_set_status = store.aset_status

    async def recording_set_status(job_id, new, *args, **kwargs):
        if new is JobStatus.COMPLETED:
            events.append("complete")
        return await real_set_status(job_id, new, *args, **kwargs)

    monkeypatch.setattr(store, "aset_status", recording_set_status)
    return store, events


@pytest.mark.parametrize("retire", [False, True], ids=["owned", "retired"])
async def test_async_publication_stores_before_completed_cas(tmp_path, monkeypatch, retire):
    request_id = f"crawl_order_{retire}"
    store, events = await _ordered_publication_setup(tmp_path, monkeypatch, request_id)
    execute = _execute_for(store, request_id, retire)
    try:
        await _run_async_crawl(request_id, store, _RecordingStore(events=events), execute=execute)
        row = await store.aload(request_id)
        assert row is not None and row.status is JobStatus.COMPLETED
        assert events == [f"put:{request_id}:caller", "complete"]
    finally:
        store.close()


@pytest.mark.parametrize("retire", [False, True], ids=["owned", "retired"])
async def test_publication_refusal_records_failed_and_replay_refuses_typed(tmp_path, retire):
    request_id = f"crawl_refusal_{retire}"
    store = _single_shot_store(tmp_path, request_id)
    execute = _execute_for(store, request_id, retire)
    try:
        await _run_async_crawl(request_id, store, _RefusingStore(), execute=execute)
        await _assert_failed_row(store, request_id)
        with pytest.raises(DomainError) as raised:
            await stored_response_payload(request_id, store, None, "caller")
        assert (raised.value.status, raised.value.code) == (507, "result_store_refused")
    finally:
        store.close()


async def test_async_runner_propagates_delivery_failures_and_false_success(tmp_path):
    request_id = "crawl_delivery_failed"
    store = _single_shot_store(tmp_path, request_id)
    captured: list[dict[str, object]] = []
    execute = _static_execute(_envelope(request_id, results=[], delivery_failures=[0]))
    try:
        await _run_async_crawl(request_id, store, _RecordingStore(captured=captured), execute=execute)
        row = await store.aload(request_id)
        assert row is not None and row.results
        assert row.results[0]["success"] is False
        assert row.results[0]["delivery_failures"] == [0]
        assert captured and captured[0]["delivery_failures"] == [0]
    finally:
        store.close()


async def test_spill_refusal_names_a_result_without_normalized_url(tmp_path):
    """Covers the admission fallback when a refused result carries only original_url."""
    store = _OversizeSpill(tmp_path / "name.db")
    try:
        result = engine_result(
            "http://example.test/only-original",
            "rendered",
            normalized_url=None,
            html="<html>body</html>",
        )
        await spill_result(store, "r-name", 0, result, max_payload_bytes=4096)
        [named] = await store.aload_ordered("r-name", policy=UNRESTRICTED_HOST_POLICY)
    finally:
        store.close()
    assert named.classification == "payload_too_large"
    assert named.status == "failed"
    assert named.normalized_url is not None
    assert named.normalized_url.raw == "http://example.test/only-original"


async def test_spill_refusal_with_unadmittable_original_url_reraises(tmp_path):
    """Covers the refusal path when no normalized identity can be admitted."""
    store = _OversizeSpill(tmp_path / "unadmittable.db")
    try:
        result = engine_result(
            "not a url",
            "rendered",
            normalized_url=None,
            html="<html>body</html>",
        )
        with pytest.raises(PayloadTooLargeError):
            await spill_result(store, "r-bad", 0, result, max_payload_bytes=4096)
    finally:
        store.close()
