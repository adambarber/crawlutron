"""Async-crawl terminal publication: recovery, refusal and read-door guards."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from logging import WARNING
from unittest.mock import patch

import pytest

from crawlutron.models.json_value import JsonValue
from crawlutron.models.json_value import JsonValue as JsonPayload
from crawlutron.service import async_crawl_runner
from crawlutron.service.crawl_endpoint_cores import stored_response_payload
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.result_store import CrawlResultStore, PayloadTooLargeError
from crawlutron.storage.safe_db import allow_on_loop
from tests import _publication_harness as _pub
from tests._api_harnesses import admitted_webhook
from tests._job_harnesses import make_job_store

ROOT = _pub.ROOT
_envelope = _pub.envelope
_retiring_execute = _pub.retiring_execute
_run_publication = _pub.run_async_crawl
_static_execute = _pub.static_execute
_assert_failed_row = _pub.assert_failed_row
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


async def _run(request_id: str, store, result_store, webhook=None) -> None:
    await _run_publication(request_id, store, result_store, webhook=webhook)


def _shot_store(tmp_path, request_id: str):
    store = make_job_store(tmp_path)
    with allow_on_loop():
        store.create_single_shot(request_id, ROOT, {}, owner="caller")
    return store


def _set_execute(monkeypatch, execute) -> None:
    monkeypatch.setattr(async_crawl_runner, "execute_crawl", execute)


async def _run_logged(request_id, store, result_store, caplog, *, webhook=None) -> None:
    with caplog.at_level(WARNING, logger=CRAWLER_LOG):
        await _run(request_id, store, result_store, webhook=webhook)


async def _published_state(store, request_id: str, caplog):
    row = await store.aload(request_id)
    traces = [record.message for record in caplog.records if record.name == CRAWLER_LOG]
    return row, traces


def _store_pair(tmp_path, request_id: str):
    return _shot_store(tmp_path, request_id), CrawlResultStore(tmp_path / "results.db")


async def _run_recorded_webhook(request_id, store, result_store, caplog, payloads):
    with patch(
        "crawlutron.service.webhooks.post_webhook_guarded",
        new=_webhook_recorder(payloads),
    ):
        await _run_logged(
            request_id,
            store,
            result_store,
            caplog,
            webhook=admitted_webhook("https://webhook.example.com/cb"),
        )


def _webhook_recorder(payloads: list[dict[str, object]]):
    async def record_delivery(_target, payload):
        payloads.append(payload)

    return record_delivery


def _refusing_status(store, refused: JobStatus):
    real_status = store.aset_status

    async def refuse(job_id, new, *args, **kwargs):
        if new is refused:
            return False
        return await real_status(job_id, new, *args, **kwargs)

    return refuse


def _stage_row_count(result_db, table: str) -> int:
    with closing(sqlite3.connect(result_db)) as conn:
        row = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE request_id LIKE 'stage:%'").fetchone()
    assert row is not None
    return int(row[0])


async def _refuse_promote(*_args, **_kwargs):
    return False


async def test_a_retired_single_shot_row_is_recovered_to_completed(tmp_path, monkeypatch, caplog):
    """Recovery retiring the row mid-crawl must not drop the finished payload."""
    request_id = "crawl_retired_recovered"
    store = _shot_store(tmp_path, request_id)

    _set_execute(monkeypatch, _retiring_execute(store, request_id))
    result_store = _RecordingResultStore()
    try:
        await _run_logged(request_id, store, result_store, caplog)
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
    store = _shot_store(tmp_path, request_id)

    _set_execute(monkeypatch, _static_execute(_envelope(request_id)))
    result_store = _RefusingResultStore(refusal)
    success_payloads: list[dict[str, object]] = []
    try:
        await _run_recorded_webhook(request_id, store, result_store, caplog, success_payloads)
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
    store = _shot_store(tmp_path, request_id)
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


async def test_staged_publication_orders_stage_before_completed_cas_and_promote(tmp_path, monkeypatch):
    """Order mutant: CAS before staging or promotion before CAS turns this red."""
    request_id = "crawl_order_events"
    store = _shot_store(tmp_path, request_id)
    result_store = CrawlResultStore(tmp_path / "results.db")
    events: list[str] = []
    real_stage = result_store.aput_staged
    real_promote = result_store.apromote_staged

    async def stage(*args, **kwargs):
        events.append("stage")
        await real_stage(*args, **kwargs)

    async def promote(*args, **kwargs):
        events.append("promote")
        return await real_promote(*args, **kwargs)

    real_status = store.aset_status

    async def status(job_id, new, *args, **kwargs):
        if new is JobStatus.COMPLETED:
            events.append("complete")
        return await real_status(job_id, new, *args, **kwargs)

    monkeypatch.setattr(result_store, "aput_staged", stage)
    monkeypatch.setattr(result_store, "apromote_staged", promote)
    monkeypatch.setattr(store, "aset_status", status)
    _set_execute(monkeypatch, _static_execute(_envelope(request_id)))
    try:
        await _run(request_id, store, result_store)
        row = await store.aload(request_id)
        assert row is not None and row.status is JobStatus.COMPLETED
        assert events == ["stage", "complete", "promote"]
        assert await result_store.aget(request_id) is not None
    finally:
        store.close()
        result_store.close()


async def test_lost_cas_discards_stage_and_keeps_winner_payload(tmp_path, monkeypatch, caplog):
    """A loser that staged before losing the CAS never overwrites the winner's row."""
    request_id = "crawl_loser_race"
    store = _shot_store(tmp_path, request_id)
    result_store = CrawlResultStore(tmp_path / "results.db")
    winner: JsonValue = {"request_id": request_id, "winner": True}
    discarded: list[str] = []
    real_stage = result_store.aput_staged
    real_discard = result_store.adiscard_staged

    async def racing_stage(rid, payload, *, owner, claim_token):
        await real_stage(rid, payload, owner=owner, claim_token=claim_token)
        with allow_on_loop():
            result_store.put(rid, winner, owner="caller")

    async def discard(*args, **kwargs):
        discarded.append("discard")
        return await real_discard(*args, **kwargs)

    monkeypatch.setattr(result_store, "aput_staged", racing_stage)
    monkeypatch.setattr(result_store, "adiscard_staged", discard)
    monkeypatch.setattr(store, "aset_status", _refusing_status(store, JobStatus.COMPLETED))
    _set_execute(monkeypatch, _static_execute(_envelope(request_id)))
    try:
        await _run_logged(request_id, store, result_store, caplog)
        assert await result_store.aget(request_id) == winner
        assert discarded == ["discard"]
        assert "crawl_completion_cas_lost" in [record.message for record in caplog.records]
        assert _stage_row_count(tmp_path / "results.db", "results") == 0
    finally:
        store.close()
        result_store.close()


async def test_real_store_refusal_fails_the_job_without_a_final_row(tmp_path, monkeypatch):
    request_id = "crawl_real_refusal"
    store = _shot_store(tmp_path, request_id)
    result_store = CrawlResultStore(tmp_path / "results.db", max_total_bytes=8)
    _set_execute(monkeypatch, _static_execute(_envelope(request_id)))
    try:
        await _run(request_id, store, result_store)
        await _assert_failed_row(store, request_id, result_store)
    finally:
        store.close()
        result_store.close()


@pytest.mark.parametrize("fail_on_second", [False, True], ids=["first-save", "second-save"])
async def test_retired_publish_save_failure_logs_named_cas_loss(
    tmp_path, monkeypatch, caplog, fail_on_second
):
    request_id = f"crawl_retired_save_{fail_on_second}"
    store = _shot_store(tmp_path, request_id)
    result_store = CrawlResultStore(tmp_path / "results.db", max_total_bytes=8)
    calls = {"asave": 0}
    real_asave = store.asave

    async def failing_asave(fresh):
        if fresh.status is JobStatus.FAILED:
            calls["asave"] += 1
            if calls["asave"] == (2 if fail_on_second else 1):
                return False
        return await real_asave(fresh)

    monkeypatch.setattr(store, "asave", failing_asave)
    _set_execute(monkeypatch, _retiring_execute(store, request_id))
    try:
        await _run_logged(request_id, store, result_store, caplog)
        reasons = [
            record.reason for record in caplog.records if record.message == "crawl_completion_cas_lost"
        ]
        expected = "retired_refusal_save_failed" if fail_on_second else "retired_row_moved"
        assert expected in reasons
        assert await result_store.aget(request_id) is None
    finally:
        store.close()
        result_store.close()


async def test_retired_refusal_delivers_failure_webhook(tmp_path, monkeypatch):
    request_id = "crawl_retired_webhook"
    store = _shot_store(tmp_path, request_id)
    result_store = CrawlResultStore(tmp_path / "results.db", max_total_bytes=8)
    payloads: list[dict[str, object]] = []
    record_delivery = _webhook_recorder(payloads)
    _set_execute(monkeypatch, _retiring_execute(store, request_id))
    try:
        with patch("crawlutron.service.webhooks.post_webhook_guarded", new=record_delivery):
            await _run(
                request_id,
                store,
                result_store,
                webhook=admitted_webhook("https://webhook.example.com/cb"),
            )
        await _assert_failed_row(store, request_id, result_store)
        assert payloads and payloads[0]["success"] is False
    finally:
        store.close()
        result_store.close()


async def _promote_failure_run(tmp_path, monkeypatch, caplog, *, retired: bool, refuse):
    request_id = f"crawl_promote_lost_{retired}"
    store = _shot_store(tmp_path, request_id)
    result_store = CrawlResultStore(tmp_path / "results.db")
    payloads: list[dict[str, object]] = []
    monkeypatch.setattr(result_store, "apromote_staged", refuse)
    execute = _retiring_execute(store, request_id) if retired else _static_execute(_envelope(request_id))
    _set_execute(monkeypatch, execute)
    try:
        await _run_recorded_webhook(request_id, store, result_store, caplog, payloads)
        row = await store.aload(request_id)
        assert row is not None and row.status is JobStatus.FAILED, (
            "a post-CAS promote failure must fail the completed row, never leave it unrealizable"
        )
        assert "result_store_refused" in (row.error or "")
        assert payloads and payloads[0]["success"] is False
        assert await result_store.aget(request_id) is None
        assert _stage_row_count(tmp_path / "results.db", "results") == 0
        traces = [record.message for record in caplog.records if record.name == CRAWLER_LOG]
        assert "crawl_result_promote_failed" in traces
    finally:
        store.close()
        result_store.close()


async def test_promote_failure_names_the_lost_publication(tmp_path, monkeypatch, caplog):
    await _promote_failure_run(tmp_path, monkeypatch, caplog, retired=False, refuse=_refuse_promote)


async def test_promote_exception_fails_the_completed_row_and_delivers_failure_webhook(
    tmp_path, monkeypatch, caplog
):
    async def raising_promote(*_args, **_kwargs):
        raise OSError("promote disk full")

    await _promote_failure_run(tmp_path, monkeypatch, caplog, retired=False, refuse=raising_promote)


async def test_retired_promote_failure_fails_the_row_and_delivers_failure_webhook(
    tmp_path, monkeypatch, caplog
):
    await _promote_failure_run(tmp_path, monkeypatch, caplog, retired=True, refuse=_refuse_promote)


async def test_retired_row_completed_cas_refusal_discards_the_stage(tmp_path, monkeypatch, caplog):
    """A retired row whose FAILED->COMPLETED CAS is refused logs the named loss and drops the stage."""
    request_id = "crawl_retired_cas_refused"
    store, result_store = _store_pair(tmp_path, request_id)
    monkeypatch.setattr(store, "aset_status", _refusing_status(store, JobStatus.COMPLETED))
    _set_execute(monkeypatch, _retiring_execute(store, request_id))
    try:
        await _run_logged(request_id, store, result_store, caplog)
        row = await store.aload(request_id)
        assert row is not None and row.status is JobStatus.FAILED
        reasons = [
            record.reason for record in caplog.records if record.message == "crawl_completion_cas_lost"
        ]
        assert "retired_cas_refused" in reasons
        assert await result_store.aget(request_id) is None
        assert _stage_row_count(tmp_path / "results.db", "results") == 0
        assert _stage_row_count(tmp_path / "results.db", "result_chunks") == 0
    finally:
        store.close()
        result_store.close()


async def test_promote_failure_with_refused_fail_cas_logs_the_lost_failure(tmp_path, monkeypatch, caplog):
    """When the post-promote failure CAS is also refused, the loss is still logged."""
    request_id = "crawl_promote_fail_lost_cas"
    store, result_store = _store_pair(tmp_path, request_id)
    monkeypatch.setattr(store, "aset_status", _refusing_status(store, JobStatus.FAILED))
    monkeypatch.setattr(result_store, "apromote_staged", _refuse_promote)
    _set_execute(monkeypatch, _static_execute(_envelope(request_id)))
    try:
        await _run_logged(request_id, store, result_store, caplog)
        traces = [record.message for record in caplog.records if record.name == CRAWLER_LOG]
        assert "crawl_completion_failure_lost" in traces
        assert "crawl_result_promote_failed" in traces
    finally:
        store.close()
        result_store.close()


async def test_owned_failure_cas_refusal_logs_failure_lost(tmp_path, monkeypatch, caplog):
    """A refused RUNNING->FAILED CAS after a storage refusal still logs the lost failure."""
    request_id = "crawl_failure_cas_refused"
    store = _shot_store(tmp_path, request_id)
    monkeypatch.setattr(store, "aset_status", _refusing_status(store, JobStatus.FAILED))
    _set_execute(monkeypatch, _static_execute(_envelope(request_id)))
    try:
        await _run_logged(request_id, store, _RefusingResultStore(RuntimeError("refused")), caplog)
        traces = [record.message for record in caplog.records if record.name == CRAWLER_LOG]
        assert "crawl_completion_failure_lost" in traces
    finally:
        store.close()
