"""Contract tests: the SDK client against the real crawlutron ASGI app.

No browser is launched and no external network is reached: these endpoints are
read-only or pure (admission), so a fresh app per test is hermetic.
"""

from __future__ import annotations

import pathlib

import httpx
import pytest
from fastapi import FastAPI

from crawlutron.config.settings import CrawlerSettings
from crawlutron.service.store_shutdown import close_app_stores
from crawlutron_sdk import CrawlutronClient, CrawlutronUnauthorizedError
from crawlutron_sdk.models import AdmitRequest


def _new_client(tmp_path: pathlib.Path) -> tuple[FastAPI, CrawlutronClient]:
    """A fresh app and its SDK client; the caller closes both."""
    from tests._app_factory import checked_create_app

    settings = CrawlerSettings(
        cache_dir=str(tmp_path / "cache"),
        log_file=str(tmp_path / "crawlutron.log"),
    )
    app = checked_create_app(settings)
    transport = httpx.ASGITransport(app=app)
    return app, CrawlutronClient(transport=transport, base_url="http://test")


@pytest.fixture
async def app_client(tmp_path):
    app, client = _new_client(tmp_path)
    try:
        yield client
    finally:
        await client.aclose()
        await close_app_stores(app)


@pytest.mark.asyncio
async def test_new_client_settings_are_scratch_local(tmp_path: pathlib.Path):
    """#2456: SDK app settings keep cache and log under tmp_path, never repo ./cache or ./logs."""
    from tests._app_factory import assert_settings_point_at, repo_artifact_snapshot

    before = repo_artifact_snapshot()
    app, client = _new_client(tmp_path)
    try:
        settings = app.state.crawler_settings
        assert_settings_point_at(settings, cache_dir=tmp_path / "cache", log_file=tmp_path / "crawlutron.log")
        assert (
            pathlib.Path(app.state.job_store.db_path).resolve()
            == (tmp_path / "cache" / "crawler.db").resolve()
        )
    finally:
        await client.aclose()
        await close_app_stores(app)
    assert repo_artifact_snapshot() == before, "SDK app touched repo cache/logs"


@pytest.mark.asyncio
async def test_health(app_client: CrawlutronClient):
    health = await app_client.health()
    assert health.status == "ok"


@pytest.mark.asyncio
async def test_capabilities(app_client: CrawlutronClient):
    caps = await app_client.capabilities()
    assert caps.service
    assert caps.version
    assert "HTTP_DECLARED_CRAWLER" in caps.supported_strategies
    assert caps.features.get("async_mode") is True
    assert caps.features.get("captcha_solving") is False


@pytest.mark.asyncio
async def test_admit(app_client: CrawlutronClient):
    verdict = await app_client.admit(AdmitRequest(url="https://example.com/"))
    assert verdict.admitted is True
    assert verdict.canonical_url is not None


@pytest.mark.asyncio
async def test_admit_refuses_userinfo(app_client: CrawlutronClient):
    verdict = await app_client.admit(AdmitRequest(url="http://user:pass@example.com/"))
    assert verdict.admitted is False
    assert verdict.classification == "userinfo_refused"


@pytest.mark.asyncio
async def test_agent_hints(app_client: CrawlutronClient):
    hints = await app_client.agent_hints()
    assert hints.service
    assert isinstance(hints.guidance, list)
    assert len(hints.guidance) > 0


@pytest.mark.asyncio
async def test_ready(app_client: CrawlutronClient):
    ready = await app_client.ready()
    assert ready.status in {"ready", "saturated"}
    assert isinstance(ready.active_requests, int)
    assert isinstance(ready.saturated, bool)


@pytest.mark.asyncio
async def test_client_context_manager_closes(tmp_path: pathlib.Path):
    app, client = _new_client(tmp_path)
    try:
        async with client:
            health = await client.health()
        assert health.status == "ok"
    finally:
        await close_app_stores(app)


@pytest.mark.asyncio
async def test_policy_suggestions_unauthenticated_refused(app_client: CrawlutronClient):
    """The rollup is per-tenant: an unauthenticated SDK caller is refused 401."""
    with pytest.raises(CrawlutronUnauthorizedError):
        await app_client.policy_suggestions()
