"""The per-page content-length body cap must scale with real concurrency.

``_effective_max_content_length`` scales with concurrency, but the strategy
never passed it, always falling back to the settings floor.
"""

import pytest

from tests._fetcher_factories import invoke_http_strategy
from tests._policy_factories import http_strategy_policy

EXPECTED_SCALED = (1024**3) // 512  # RAM budget (1 GiB) / concurrency


def _default_body_cap() -> int:
    """The cap an omitted concurrency yields: the settings default, stated explicitly."""
    from crawlutron.config.settings_cache import get_cached_settings
    from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
    from crawlutron.transport.content_cache_key import effective_max_content_length

    return effective_max_content_length(
        CrawlPolicyLimits(), global_concurrency=get_cached_settings().global_concurrency
    )


def _page_resp(url):
    class Resp:
        status_code = 200
        headers = {"content-type": "text/html"}
        body = b"<html><body><p>Hello world, enough text to render here.</p></body></html>"
        final_url = url
        elapsed_ms = 2

    return Resp()


@pytest.mark.parametrize(
    ("global_concurrency", "expected_cap"),
    [
        (512, EXPECTED_SCALED),
        (None, None),
    ],
)
async def test_http_strategy_result_cap_follows_concurrency(monkeypatch, global_concurrency, expected_cap):
    """Explicit concurrency scales the cap; omitted keeps the settings default."""
    if expected_cap is None:
        expected_cap = _default_body_cap()
    seen: list[int] = []
    result = await invoke_http_strategy(
        monkeypatch,
        policy=http_strategy_policy(extraction="full"),
        resp=_page_resp,
        global_concurrency=global_concurrency,
        cap_capture=seen,
    )
    assert result.status == "success"
    assert seen == [expected_cap]


async def test_crawl_request_threads_active_concurrency_to_fetcher():
    """End to end: the crawl's own settings.global_concurrency sizes the cap."""
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron.orchestration.engine import crawl_request

    seen: list[int] = []

    async def fetcher(url, headers, timeout, max_content_length=0):
        if url.path == "/robots.txt":

            class RobotsResp:
                status_code = 404
                headers = {}
                body = b""
                final_url = url
                elapsed_ms = 1

            return RobotsResp()
        seen.append(max_content_length)
        return _page_resp(url)

    settings = CrawlerSettings(global_concurrency=512)
    result = await crawl_request(
        {"urls": ["http://example.com/"]},
        settings=settings,
        http_fetcher=fetcher,
        cffi_fetcher=fetcher,
        browser_worker=None,
    )
    assert len(result["results"]) == 1
    assert seen == [EXPECTED_SCALED]


def test_a_settings_failure_falls_back_to_four_workers(monkeypatch):
    """The documented fallback concurrency: 8 MiB over 4 workers is a 2 MiB cap."""
    from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
    from crawlutron.transport import content_cache_key

    def explode():
        raise RuntimeError("settings unparseable")

    monkeypatch.setattr("crawlutron.config.settings_cache.get_cached_settings", explode)
    monkeypatch.setattr(content_cache_key, "content_ram_budget_bytes", lambda: 8 * 1024 * 1024)
    monkeypatch.setattr(content_cache_key, "worker_count", lambda: 1)
    assert content_cache_key.effective_max_content_length(CrawlPolicyLimits()) == 2 * 1024 * 1024
