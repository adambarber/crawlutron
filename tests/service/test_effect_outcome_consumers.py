"""Effect outcome consumers: REST sync-crawl and webhook delivery fail closed."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

import httpx
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from crawlutron.config.settings import CrawlerSettings
from crawlutron.health.readiness import READINESS_STATE
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.runtime.metrics import get_metrics
from crawlutron.service import effects, webhooks
from crawlutron.service.async_crawl_publication import deliver_failure_webhook, deliver_webhook
from crawlutron.service.crawl_executor import CrawlRefusalError
from crawlutron.service.effects import EffectContainer
from crawlutron.service.errors import DomainError
from crawlutron.storage.result_store import CrawlResultStore, CrawlSpillStore
from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
from crawlutron_rest.api import crawl_endpoint
from crawlutron_rest.api.exceptions import http_exception_handler
from tests._api_harnesses import admitted_webhook
from tests._app_factory import service_app
from tests._fetcher_factories import make_crawl_payload
from tests._job_harnesses import make_job_store

_SCOPE = {"type": "http", "method": "POST", "path": "/v1/crawl", "headers": [], "query_string": b""}
_SECRET_CRASH = "boom https://user:secret@example.com/path?token=s3cr3t"
_REDACTED_CRASH = "boom https://[REDACTED]@example.com/path?token=[REDACTED]"


class _DisconnectedRequest(Request):
    """A client that yields once so the crawl task starts, then disconnects."""

    def __init__(self) -> None:
        super().__init__(_SCOPE)

    async def is_disconnected(self) -> bool:
        await asyncio.sleep(0)
        return True


def _install_execute_crawl(monkeypatch, op: Callable[[], Awaitable[object]]) -> None:
    """Drive the REST seam: preserve execute_crawl's signature and await one op."""

    async def _execute(
        payload, *, settings, shutdown_event, url_pairs=None, spill_store=None, policy_file_sha256=None
    ):
        del payload, settings, shutdown_event
        del url_pairs, spill_store, policy_file_sha256
        return await op()

    monkeypatch.setattr(crawl_endpoint, "execute_crawl", _execute)


def _install_webhook_guard(monkeypatch, op: Callable[[], Awaitable[None]]) -> None:
    """Drive the webhook seam: preserve post_webhook_guarded's signature and await one op."""

    async def _post_webhook_guarded(target, payload):
        _ = target, payload
        await op()

    monkeypatch.setattr(webhooks, "post_webhook_guarded", _post_webhook_guarded)


async def test_rest_sync_crawl_rejects_effect_failure_with_exact_domain_envelope(
    async_client, base_url, monkeypatch
):
    """Mutant: dropping raise_for_effect_failure turns the refusal into a 500."""
    refusal = DomainError(409, "sync_crawl_conflict", "sync crawl already finished", {"state": "done"})

    async def _failing() -> object:
        raise refusal

    _install_execute_crawl(monkeypatch, _failing)
    payload = make_crawl_payload(f"{base_url}/", policy={"strategies": [HTTP_DECLARED_CRAWLER]})
    response = await async_client.post("/v1/crawl", json=payload)
    assert response.status_code == 409, response.text
    assert response.json() == {
        "code": "sync_crawl_conflict",
        "message": "sync crawl already finished",
        "details": {"state": "done"},
    }


async def test_rest_sync_crawl_effect_crash_is_500_internal_error_with_redacted_log(
    base_url, monkeypatch, caplog
):
    """Mutant: dropping raise_for_effect_failure logs IndexError instead of the redacted crash."""
    _install_execute_crawl(monkeypatch, lambda: _raise_later(RuntimeError(_SECRET_CRASH)))
    payload = make_crawl_payload(f"{base_url}/", policy={"strategies": [HTTP_DECLARED_CRAWLER]})
    transport = httpx.ASGITransport(app=service_app(), raise_app_exceptions=False)
    with caplog.at_level(logging.ERROR):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/v1/crawl", json=payload)
    assert response.status_code == 500, response.text
    assert response.json() == {
        "code": "internal_error",
        "message": "Unhandled exception in request handling",
        "details": {},
    }
    assert "s3cr3t" not in response.text
    records = [r for r in caplog.records if r.getMessage() == "unhandled_request_error"]
    assert len(records) == 1
    assert records[0].__dict__["error_detail"] == _REDACTED_CRASH


async def _raise_later(error: Exception) -> None:
    raise error


async def test_rest_sync_crawl_value_error_refusal_logs_and_counts_metric(
    async_client, base_url, monkeypatch, caplog
):
    """Mutant: classifying ValueError as CRASHED returns 500 and bypasses the gate metric."""
    refusal = CrawlRefusalError("invalid_url")

    async def _failing() -> object:
        raise refusal

    _install_execute_crawl(monkeypatch, _failing)
    metrics = get_metrics()
    before_errors = (await metrics.snapshot()).crawl_errors_total
    before_active = READINESS_STATE.snapshot().active_requests
    payload = make_crawl_payload(f"{base_url}/", policy={"strategies": [HTTP_DECLARED_CRAWLER]})
    with caplog.at_level(logging.WARNING):
        response = await async_client.post("/v1/crawl", json=payload)
    assert response.status_code == 422, response.text
    assert response.json() == {
        "code": "validation_error",
        "message": "Request validation failed",
        "details": {"errors": [{"msg": "invalid_url"}]},
    }
    messages = [record.getMessage() for record in caplog.records]
    assert "crawl_request_rejected" in messages
    assert (await metrics.snapshot()).crawl_errors_total == before_errors + 1
    assert READINESS_STATE.snapshot().active_requests == before_active


async def test_rest_sync_crawl_disconnect_499_keeps_http_exception_envelope(tmp_path, monkeypatch):
    """Mutant: classifying HTTPException(499) as CRASHED returns 500 internal_error."""
    started: list[int] = []
    cancelled: list[int] = []

    async def _hang() -> object:
        started.append(1)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(1)
            raise
        return None

    _install_execute_crawl(monkeypatch, _hang)
    request = _DisconnectedRequest()
    with pytest.raises(HTTPException) as excinfo:
        await crawl_endpoint.crawl(
            CrawlRequest(url="http://example.test/"),
            CrawlerSettings.from_mapping({}),
            make_job_store(str(tmp_path)),
            CrawlResultStore(tmp_path / "results.db"),
            CrawlSpillStore(tmp_path / "spills.db"),
            asyncio.Event(),
            request=request,
        )
    assert excinfo.value.status_code == 499
    assert started == [1]
    assert cancelled == [1]
    response = await http_exception_handler(request, excinfo.value)
    assert response.status_code == 499
    assert json.loads(bytes(response.body)) == {
        "code": "client_disconnected",
        "message": "Client disconnected before the crawl completed",
        "details": {},
    }


async def test_deliver_webhook_raises_effect_failure_refusal(monkeypatch):
    """Mutant: dropping raise_for_effect_failure lets the failed webhook return silently."""
    refusal = DomainError(410, "webhook_gone", "receiver removed", {"attempt": 1})

    async def _failing() -> None:
        raise refusal

    _install_webhook_guard(monkeypatch, _failing)
    target = admitted_webhook("https://webhook.example.com/cb")
    with pytest.raises(DomainError) as excinfo:
        await deliver_webhook(target, {"a": 1}, EffectContainer())
    assert excinfo.value is refusal


async def test_deliver_webhook_raises_effect_crash_error(monkeypatch):
    """Mutant: dropping raise_for_effect_failure lets the crashed webhook return silently."""
    crash = RuntimeError("webhook boom")

    async def _crashing() -> None:
        raise crash

    _install_webhook_guard(monkeypatch, _crashing)
    target = admitted_webhook("https://webhook.example.com/cb")
    with pytest.raises(effects.EffectCrashError) as excinfo:
        await deliver_webhook(target, {"a": 1}, EffectContainer())
    assert str(excinfo.value) == "webhook boom"
    assert excinfo.value.__cause__ is crash


async def test_deliver_webhook_returns_after_success(monkeypatch):
    """Quiet: a successful webhook delivery awaits the guard and returns None."""
    calls: list[str] = []

    async def _ok() -> None:
        calls.append("delivered")

    _install_webhook_guard(monkeypatch, _ok)
    target = admitted_webhook("https://webhook.example.com/cb")
    await deliver_webhook(target, {"a": 1}, EffectContainer())
    assert calls == ["delivered"]


async def test_deliver_webhook_does_not_raise_on_timeout(monkeypatch):
    """Quiet: a TIMED_OUT webhook is best-effort and returns None."""
    from tests._clocks import stalled_loop_clock

    stalled_loop_clock(monkeypatch, jump=1_000_000.0, arm_below=2_000_000.0)
    started = asyncio.Event()

    async def _hang() -> None:
        started.set()
        await asyncio.Event().wait()

    _install_webhook_guard(monkeypatch, _hang)
    target = admitted_webhook("https://webhook.example.com/cb")
    await deliver_webhook(target, {"a": 1}, EffectContainer())
    assert started.is_set()


@pytest.mark.parametrize(
    "error",
    [
        DomainError(410, "webhook_gone", "receiver removed"),
        RuntimeError("webhook boom"),
    ],
    ids=["failure", "crashed"],
)
async def test_deliver_failure_webhook_suppresses_effect_failure_and_crash(monkeypatch, error):
    """Mutant: removing contextlib.suppress lets the failure webhook error reach the caller."""
    calls: list[int] = []

    async def _failing() -> None:
        calls.append(1)
        raise error

    _install_webhook_guard(monkeypatch, _failing)
    target = admitted_webhook("https://webhook.example.com/cb")
    await deliver_failure_webhook(target, "req-1", EffectContainer())
    assert calls == [1]
