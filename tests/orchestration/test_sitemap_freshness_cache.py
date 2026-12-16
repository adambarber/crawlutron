"""The sitemap freshness filter resolves the same content cache as the fetch chain (#2345)."""

from __future__ import annotations

import ast
import asyncio
import inspect
import pathlib
from dataclasses import replace

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.orchestration import request_pipeline as rp
from crawlutron.orchestration.engine import fresh_seeds
from crawlutron.orchestration.request_pipeline import PipelineDependencies, PipelineState
from crawlutron.orchestration.resource_governor import resource_governor
from crawlutron.storage import result_store
from crawlutron.transport.cache import HttpCache
from crawlutron.transport.content_cache import ContentCache
from crawlutron_admit.sensing.pressure_gates import ResourceGate
from safe_url.normalized_url import NormalizedUrl
from tests._fetch_doubles import FetcherDouble
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

ROOT = canonical("http://site.example/")
FRESH = canonical("http://site.example/fresh")
STALE = canonical("http://site.example/stale")
SITEMAP_LASTMOD = "2024-01-01T00:00:00Z"
NEWER_LASTMOD = "2025-01-01T00:00:00Z"

SITEMAP_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    f"<url><loc>{FRESH.raw}</loc><lastmod>{SITEMAP_LASTMOD}</lastmod></url>"
    f"<url><loc>{STALE.raw}</loc><lastmod>{NEWER_LASTMOD}</lastmod></url>"
    "</urlset>"
)


class _SeedCache(ContentCache):
    """A real content cache that reports exactly one URL as cached fresh."""

    def __init__(self, cache_dir: pathlib.Path, fresh: NormalizedUrl, cached_at: float) -> None:
        super().__init__(cache_dir)
        self._fresh = fresh
        self._cached_at = cached_at

    def cached_at_of(self, key: str) -> float | None:
        return self._cached_at if self._fresh.raw in key else None


def _policy() -> CrawlPolicy:
    """Sitemap discovery on, one level deep: the only path that seeds from a sitemap."""
    return CrawlPolicy.model_validate(
        {"limits": {"max_depth": 1, "max_pages": 10}, "discovery": {"sitemaps": True}}
    )


def _settings(*, content_cache_enabled: bool) -> CrawlerSettings:
    return replace(CrawlerSettings.from_mapping(), content_cache_enabled=content_cache_enabled)


def _fetcher() -> FetcherDouble:
    def _answer(url: NormalizedUrl, *_args):
        if url.path == "/sitemap.xml":
            return (200, SITEMAP_XML.encode(), "application/xml")
        return (200, b"<html><body>page</body></html>", "text/html")

    return FetcherDouble(_answer)


def _state(tmp_path: pathlib.Path, *, content_cache_enabled: bool = True) -> PipelineState:
    """The production shape under probe: ``content_cache`` is None, the cache is a dependency."""
    cache = _SeedCache(tmp_path / "content-cache", FRESH, cached_at=1_800_000_000.0)
    fetcher = _fetcher()
    return PipelineState(
        payload=CrawlRequest(url=ROOT.raw),
        settings=_settings(content_cache_enabled=content_cache_enabled),
        url_pairs=[(ROOT.raw, ROOT)],
        policy=_policy(),
        fetcher=fetcher,
        cffi=fetcher,
        host_policy=UNRESTRICTED_HOST_POLICY,
        shutdown_event=asyncio.Event(),
        browser_worker=None,
        cache=HttpCache(),
        content_cache=None,
        webhook_url=None,
        spill_store=result_store.CrawlSpillStore(":memory:"),
        dependencies=PipelineDependencies(
            get_content_cache=lambda: cache,
            fresh_seeds=fresh_seeds,
            fetch_and_decode=None,
            shared_http_cache=HttpCache(),
            resource_gate=ResourceGate(memory_ratio=lambda: 0.0, cpu_ratio=lambda: 0.0),
            resource_governor=resource_governor(),
        ),
    )


def _crawled(state: PipelineState) -> set[str]:
    """Every URL the public request pipeline actually crawled, through its one public door."""
    envelope = asyncio.run(rp.run_crawl_request(state))
    return {result.normalized_url.raw for result in envelope["results"] if result.normalized_url is not None}


def test_a_fresh_sitemap_seed_is_not_recrawled_when_state_passes_no_content_cache(tmp_path):
    crawled = _crawled(_state(tmp_path))

    assert FRESH.raw not in crawled
    assert STALE.raw in crawled


def test_a_disabled_content_cache_setting_recrawls_every_seed(tmp_path):
    """The flag still gates: disabled means the dependency cache is never consulted."""
    assert FRESH.raw in _crawled(_state(tmp_path, content_cache_enabled=False))


def test_both_sites_resolve_the_content_cache_through_one_helper():
    """Neither site may read ``state.content_cache`` directly again: both call the helper."""
    tree = ast.parse(inspect.getsource(rp))
    functions = {
        node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    for name in ("_run_job", "_seeds_for_job"):
        function = functions[name]
        reached = {node.id for node in ast.walk(function) if isinstance(node, ast.Name)}
        assert "_resolved_content_cache" in reached, f"{name} does not resolve the cache through the helper"
        direct = {
            node.attr
            for node in ast.walk(function)
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "state"
        }
        assert "content_cache" not in direct, f"{name} reads state.content_cache directly"
