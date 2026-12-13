"""Exercise every settings-backed door with one held settings object.

The readers gate measures which production files read which declared field; these
drivers are the doors it arms, split here so the gate module stays under the file budget.
"""

from __future__ import annotations

import pytest

from crawlutron.config.settings import CrawlerSettings


def armed_env(tmp_path, base_url: str) -> dict[str, str]:
    """Settings whose values arm the branches a plain default would short-circuit."""
    return {
        "CRAWLUTRON_CACHE_DIR": str(tmp_path),
        "CRAWLUTRON_LOG_FILE": str(tmp_path / "service.log"),
        "CRAWLUTRON_COOKIE_PERSISTENCE_ENABLED": "true",
        "CRAWLUTRON_COOKIE_ENCRYPTION_KEY": "settingsfix-cookie-key",
        "CRAWLUTRON_CONTENT_CACHE_ENABLED": "true",
        "CRAWLUTRON_WARMUP_URLS": f"{base_url}/warmup",
        "CRAWLUTRON_USER_AGENT": "settingsfix-agent",
        "CRAWLUTRON_HEADLESS": "false",
        "CRAWLUTRON_KEY_ADMIN_TOKEN": "settingsfix-admin",
        "CRAWLUTRON_SEARCH_PROVIDER": "auto",
        "CRAWLUTRON_TAVILY_API_KEY": "tavily-key",
        "CRAWLUTRON_BRAVE_API_KEY": "brave-key",
        "CRAWLUTRON_SERPER_API_KEY": "serper-key",
        "CRAWLUTRON_WEBHOOK_SECRET": "hook-secret",
        "CRAWLUTRON_GLOBAL_CONCURRENCY": "4",
    }


async def drive_app(
    recorder: CrawlerSettings, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    """Boot the real app on the held settings and speak to its HTTP doors."""
    from crawlutron_rest.main import create_app
    from tests._async_harnesses import serve
    from tests._lifespan_doubles import stub_heavy_teardown

    # Production reads these through the settings cache; the same values go into the
    # environment so a door that reaches the cache sees the armed configuration.
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    stand_in_settings_home(recorder, monkeypatch)
    stub_heavy_teardown(monkeypatch)
    app = create_app(settings=recorder)
    async with app.router.lifespan_context(app):
        async with serve(app) as client:
            assert (await client.get("/health")).status_code == 200
            assert (await client.get("/v1/capabilities")).status_code == 200
            admin = await client.get("/v1/keys", headers={"X-API-Key": recorder.key_admin_token})
            assert admin.status_code == 200
            crawled = await client.post("/v1/crawl", json={"url": f"{base_url}/"})
            assert crawled.status_code == 200, crawled.text
        await register_watch(app, recorder, base_url)
    await drive_renderer(recorder)
    drive_render_options(recorder, base_url)
    await drive_extraction(recorder, base_url)
    await drive_search(recorder, monkeypatch)
    drive_webhooks()
    drive_transport_doors(recorder)
    await drive_render_document(recorder, monkeypatch)


async def drive_render_document(recorder: CrawlerSettings, monkeypatch: pytest.MonkeyPatch) -> None:
    """A render's document extraction reads the held knobs at its own door.

    The fetch is refused at DNS -- the egress proxy owns resolution -- so only
    admission runs, and admission is where the deadline and ceiling are read.
    """
    from crawlutron.transport import browser
    from tests._extract_admission_harness import refuse_app_dns
    from tests._policy_factories import canonical

    refuse_app_dns(monkeypatch)
    renderer = browser.BrowserRenderer(settings=recorder)
    try:
        report = canonical("http://documents.example/report.pdf")
        assert await renderer.pdf_text_extractor(report, 1.0) == ""
        assert await renderer.pdf_text_extractor(report, None) == ""
    finally:
        await renderer.close()


def stand_in_settings_home(recorder: CrawlerSettings, monkeypatch: pytest.MonkeyPatch) -> None:
    """The process-cache door: each site's own binding stands in for that home.

    Patched before the app boots, because the app's own cache build is one of the
    reads being measured.
    """
    from crawlutron.service import webhooks
    from crawlutron.transport import content_cache

    monkeypatch.setattr(webhooks, "get_cached_settings", lambda: recorder)
    monkeypatch.setattr(content_cache, "get_cached_settings", lambda: recorder)


def drive_transport_doors(recorder: CrawlerSettings) -> None:
    """The shared cache TTL and the three connection-pool limits, at their doors."""
    from crawlutron.transport import content_cache, pooled_clients

    content_cache.shared_content_cache()
    pooled_clients.get_async_http_client(recorder)


async def register_watch(app, recorder: CrawlerSettings, base_url: str) -> None:
    """One watch registration through the shared core the REST and MCP doors run."""
    from crawlutron.models.caller_identity import CallerIdentity
    from crawlutron.models.watch_create_request import WatchCreateRequest
    from crawlutron.service.watch_cores import register_watch_core

    await register_watch_core(
        WatchCreateRequest(url=f"{base_url}/watched", interval_seconds=60),
        app.state.watch_store,
        recorder,
        CallerIdentity(caller_id="gate-caller", authenticated=True),
        interval_floor=0.0,
    )


async def drive_renderer(recorder: CrawlerSettings) -> None:
    """Build the real renderer on the held settings and ask for its launch kwargs."""
    from crawlutron.transport.browser import BrowserRenderer

    renderer = BrowserRenderer(settings=recorder)
    try:
        assert renderer.driver.browser_kwargs({})["headless"] is False
    finally:
        await renderer.close()


def drive_render_options(recorder: CrawlerSettings, base_url: str) -> None:
    """The /v1/render option funnel merges the request over the settings defaults."""
    from crawlutron.models.render_request import RenderRequest
    from crawlutron.service.render import render_options_for

    render_options_for(RenderRequest(url=f"{base_url}/"), recorder)


async def drive_extraction(recorder: CrawlerSettings, base_url: str) -> None:
    """One document extraction carries the deadline and ceiling; one markup extraction the caps."""
    from crawlutron.transport.content_pipeline import run_extraction

    await run_extraction(
        content=b"%PDF-1.4\n% settings gate\n",
        decoded="",
        content_type="application/pdf",
        final_url=None,
        default_method="http_body",
        markdown=False,
        settings=recorder,
    )
    await run_extraction(
        content=f'<html><body><a href="{base_url}/">x</a></body></html>',
        decoded="x",
        content_type="text/html",
        final_url=None,
        default_method="http_html",
        markdown=True,
        settings=recorder,
    )


async def drive_search(recorder: CrawlerSettings, monkeypatch: pytest.MonkeyPatch) -> None:
    """One search call: provider resolution reads the keys, the handler its limits."""
    from crawlutron.models.search_request import SearchRequest
    from crawlutron.search import endpoint as endpoint_module
    from crawlutron.search.providers_api import get_search_provider

    provider = get_search_provider(recorder)

    async def _no_results(_query: str, _limit: int, _timeout: float) -> list[object]:
        return []

    monkeypatch.setattr(provider, "search", _no_results)
    monkeypatch.setattr(endpoint_module, "get_search_provider", lambda _settings: provider)
    await endpoint_module.search(SearchRequest(query="settings gate"), settings=recorder)


def drive_webhooks() -> None:
    """The two settings-backed webhook knobs, read at their own doors."""
    from crawlutron.service import webhooks

    webhooks.max_webhook_size()
    webhooks.webhook_secret()
