"""Spill-store wiring for the watch sweep: shared object injected at the sweep
constructor, threaded to execute_crawl, never a private per-check store (#765).
"""

import asyncio
from typing import cast

import pytest
from fastapi import FastAPI

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.service.watch_sweep import WatchSweeper
from crawlutron.storage.result_store import CrawlSpillStore
from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical
from tests._watch_harnesses import WATCH_INTERVAL, register_watch

NOW = 1_700_000_000.0
INTERVAL = WATCH_INTERVAL


async def test_watch_sweep_reuses_shared_spill_store(watch_store, monkeypatch):
    """Watch sweep threads the shared store into execute_crawl on every pass:
    zero private stores and the same object across two passes (#765)."""
    shared = CrawlSpillStore(":memory:")
    seen_stores: list[object] = []

    from crawlutron.service import crawl_executor as ce

    original_crawl_request = ce.crawl_request

    async def recording_crawl_request(payload, *, spill_store=None, **kwargs):
        seen_stores.append(spill_store)
        return await original_crawl_request(payload, spill_store=spill_store, **kwargs)

    monkeypatch.setattr(ce, "crawl_request", recording_crawl_request)

    sweeper = WatchSweeper(
        watch_store,
        host_policy=UNRESTRICTED_HOST_POLICY,
        settings=CrawlerSettings.from_mapping(),
        spill_store=shared,
    )
    register_watch(watch_store, canonical("https://one.example.test/"), owner="key_a")
    register_watch(watch_store, canonical("https://two.example.test/"), owner="key_a")
    await sweeper.sweep_once(now=NOW)
    await sweeper.sweep_once(now=NOW + INTERVAL)
    assert all(store is shared for store in seen_stores), f"stores: {seen_stores}"
    assert len(seen_stores) >= 2, f"expected at least two checks, got: {seen_stores}"


async def test_watch_sweep_missing_shared_store_is_fail_closed():
    """The watch sweep's composition root fails closed when app.state.spill_store
    is not wired, naming the wiring site (#765)."""
    from crawlutron_rest.sweep_lifecycle import start_sweeps

    class _State:
        pass

    class _App:
        def __init__(self) -> None:
            self.state = _State()

    app = _App()  # no spill_store wired
    settings = CrawlerSettings.from_mapping()
    stop = asyncio.Event()
    with pytest.raises(RuntimeError, match="sweep_lifecycle.start_sweeps"):
        await start_sweeps(cast(FastAPI, app), settings, stop)


@pytest.mark.parametrize("spill_store", [CrawlSpillStore(":memory:"), None])
async def test_execute_crawl_boundary_matrix(spill_store, monkeypatch):
    """execute_crawl passes spill_store straight through: an injected store
    arrives, no store arrives as None (private store bound downstream), and no
    module-app consultation happens at the core door (#765 re-coupling guard)."""
    from crawlutron.service import crawl_executor as ce

    settings = CrawlerSettings.from_mapping()
    req = CrawlRequest(
        url="https://example.com/",
        policy=CrawlPolicy(strategies=[HTTP_DECLARED_CRAWLER]),
    )

    seen: dict[str, object] = {}

    async def fake(payload, *, spill_store=None, **kwargs):
        seen["spill_store"] = spill_store
        return {"results": []}

    monkeypatch.setattr(ce, "crawl_request", fake)
    await ce.execute_crawl(req, settings=settings, shutdown_event=None, spill_store=spill_store)
    assert seen["spill_store"] is spill_store
