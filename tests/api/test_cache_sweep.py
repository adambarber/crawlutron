"""The app-lifespan cache maintenance pass: expired envelopes and orphan .tmp
files leave the shared cache dir on the tick, a raising prune never ends the
loop, and the lifespan starts and drains the maintenance task.
"""

import asyncio
import inspect
import os
import pathlib

import pytest

from crawlutron_admit import Count, Duration
from tests._clocks import advance_clock, arrange_clock, await_until, bounded_join
from tests._walk_primitives import clear_discovery_cache, discovered_files
from tests.chokepoint_paths import REPO_ROOT


def _envelopes(root: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """Json envelopes in a dir that CHANGES: the discovery memo is for a static tree."""
    clear_discovery_cache()
    return discovered_files(root, "*.json")


class TestMaintenanceTick:
    async def test_the_tick_removes_an_expired_envelope_and_an_orphan_tmp(self, tmp_path):
        from crawlutron.service.cache_sweep import cache_maintenance_once
        from crawlutron.transport.content_cache import ContentCache

        now = 5000.0  # past TMP_ORPHAN_MAX_AGE_SECONDS so an mtime-0 orphan is aged out
        times, clock = arrange_clock(start=0.0)

        cache = ContentCache(tmp_path, clock=clock, max_total_bytes=None)
        cache.set("cold", {"v": 1}, ttl=10)
        orphan = tmp_path / f".{cache.namespace}.junk.tmp"
        orphan.write_text("{}")
        os.utime(orphan, (0, 0))
        assert len(_envelopes(tmp_path)) == 1, "one expired envelope must exist before the tick"

        advance_clock(times, now)
        removed = cache_maintenance_once(cache=cache)

        assert removed == 2, "the expired envelope and the orphan .tmp must both go"
        assert not _envelopes(tmp_path), "the expired envelope must leave the cache dir"
        assert not orphan.exists()
        # A live entry written at the current time survives the same tick.
        hot_key = cache.make_key("hot")
        cache.set(hot_key, {"v": 2}, ttl=10)
        advance_clock(times, 1.0)
        cache_maintenance_once(cache=cache)
        assert cache.get(hot_key) == {"v": 2}


class TestRobotsPurgeSharesTheCacheClockDomain:
    """A robots TTL container's purge must stay in its own clock domain: the epoch
    sweep purged every entry, and purged-nothing must fail this test as well.
    """

    def test_a_pass_purges_exactly_the_expired_robots_entries(self, monkeypatch, tmp_path):
        from crawlutron.orchestration import engine
        from crawlutron.safety.bounded_ttl import BoundedTTLCache
        from crawlutron.service.cache_sweep import cache_maintenance_once
        from crawlutron.transport.content_cache import ContentCache
        from crawlutron.transport.robots import RobotsRules
        from crawlutron.vocabulary.robots import RobotsSource

        _times, clock = arrange_clock(start=5000.0)
        robots = BoundedTTLCache[str, RobotsRules](max_entries=8, ttl=600.0, clock=clock)
        monkeypatch.setattr(engine, "robots_cache", robots)
        value = RobotsRules([], [], None, RobotsSource.unavailable)
        robots.put("live.test", value, ttl=600.0)
        robots.put("expired.test", value, ttl=-1.0)

        content = ContentCache(tmp_path, clock=clock, max_total_bytes=None)
        cache_maintenance_once(cache=content)

        assert robots.get("live.test") is not None, "purging every entry is the bug: a live one must survive"
        assert len(robots) == 1, "exactly the expired entry must go; 0 and 2 are both wrong"
        cache_maintenance_once(cache=content)
        assert len(robots) == 1, "a second pass over one live entry must remove nothing"

    def test_no_maintenance_seam_accepts_a_foreign_clock(self):
        """A ``now``/``clock`` parameter lets a caller inject a stamp from another
        domain; the container's own clock is the only admissible one.
        """
        from crawlutron.orchestration.engine import purge_robots_cache
        from crawlutron.safety.bounded_ttl import BoundedTTLCache
        from crawlutron.service.cache_sweep import cache_maintenance_once, sweep_cache_forever

        seams = (
            BoundedTTLCache.purge_expired,
            purge_robots_cache,
            cache_maintenance_once,
            sweep_cache_forever,
        )
        for seam in seams:
            foreign = set(inspect.signature(seam).parameters) & {"now", "clock"}
            assert not foreign, f"{seam.__qualname__} accepts {sorted(foreign)}: a second clock domain"

    @pytest.mark.parametrize(
        ("ttls", "expected"),
        [
            pytest.param({"live.test": 600.0, "old.test": -1.0}, 1, id="one-live-one-expired"),
            pytest.param({"live.test": 600.0, "warm.test": 600.0}, 2, id="all-live"),
            pytest.param({}, 0, id="empty"),
        ],
    )
    async def test_one_sweep_tick_purges_exactly_the_expired_robots_entries(
        self, monkeypatch, tmp_path, ttls, expected
    ):
        """The shipped tick, not just the pass it calls: an epoch clock supplied by the
        sweep purged every robots entry, silently disabling the cache.
        """
        from crawlutron.orchestration import engine
        from crawlutron.safety.bounded_ttl import BoundedTTLCache
        from crawlutron.service import cache_sweep
        from crawlutron.transport.content_cache import ContentCache
        from crawlutron.transport.robots import RobotsRules
        from crawlutron.vocabulary.robots import RobotsSource
        from crawlutron_admit.task_scope import Grace, NamedRegistry, TaskScope

        times, clock = arrange_clock(start=5000.0)
        robots = BoundedTTLCache[str, RobotsRules](max_entries=8, ttl=600.0, clock=clock)
        monkeypatch.setattr(engine, "robots_cache", robots)
        value = RobotsRules([], [], None, RobotsSource.unavailable)
        for key, ttl in ttls.items():
            robots.put(key, value, ttl=ttl)
        assert len(robots) == len(ttls)

        # The tick's start observable is the shared cache's expired envelope: only the
        # shipped pass prunes it, so a tick that never ran cannot read as one that purged nothing.
        content = ContentCache(tmp_path, clock=clock, max_total_bytes=None)
        content.set("tick-witness", {"v": 1}, ttl=10)
        assert len(_envelopes(tmp_path)) == 1, "the witness envelope must exist before the tick"
        advance_clock(times, 100.0)
        monkeypatch.setattr(cache_sweep, "shared_content_cache", lambda: content)

        stop = asyncio.Event()
        registry = NamedRegistry("sweep-tick", Count(1), Duration(1.0))
        async with TaskScope.process(registry=registry, grace=Grace(10.0)) as scope:
            handle = await scope.spawn(lambda: cache_sweep.sweep_cache_forever(stop, interval_seconds=60.0))
            try:
                await await_until(
                    lambda: not _envelopes(tmp_path), "the sweep tick never pruned its envelope"
                )
            finally:
                # The pass runs in a worker thread and prunes content before it purges robots;
                # only joining it proves the purge landed, so the read cannot race the sibling.
                await bounded_join(stop, handle.task)
                await scope.stop(handle, Grace(10.0))

        assert len(robots) == expected, f"one tick left {len(robots)} robots entries, expected {expected}"
        for key, ttl in ttls.items():
            if ttl > 0:
                assert robots.get(key) is not None, f"the live entry {key!r} must survive the tick"


class TestNamespaceCoverage:
    def test_production_constructs_exactly_one_content_cache(self):
        """Bypass attack: a second cache dir would be swept by nothing -- the maintenance pass prunes the
        shared instance only. Production must construct exactly one ContentCache (inside
        shared_content_cache), so the shared dir IS the only live dir.
        """
        import re

        root = REPO_ROOT / "packages" / "core" / "src" / "crawlutron"
        sources = discovered_files(root, "*.py", include_content=True)
        sites = [
            str(p.relative_to(root)) for p, text in sources.items() if re.search(r"ContentCache\(", text)
        ]
        assert sites == ["transport/content_cache.py"], (
            f"new ContentCache construction site(s) {sites}: the maintenance "
            "sweep prunes only the shared instance -- wire the new dir or share it"
        )


class TestSweepLoop:
    async def test_a_raising_tick_does_not_end_the_loop(self, monkeypatch, caplog):
        from crawlutron.service import cache_sweep

        calls: list[int] = []
        stop = asyncio.Event()

        def _tick():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("prune exploded")
            stop.set()

        monkeypatch.setattr(cache_sweep, "cache_maintenance_once", _tick)

        with caplog.at_level("ERROR", logger="crawlutron.service.cache_sweep"):
            await asyncio.wait_for(
                cache_sweep.sweep_cache_forever(stop, interval_seconds=0.0),
                timeout=30,
            )

        assert len(calls) == 2, "the loop must survive a raising tick and run the next one"
        assert any("cache_maintenance_pass_failed" in r.message for r in caplog.records)


class TestLifespanWiring:
    async def test_the_lifespan_starts_and_drains_the_maintenance_task(self, monkeypatch, tmp_path):
        from tests._app_factory import wired_app

        app = wired_app(monkeypatch, tmp_path)

        async with app.router.lifespan_context(app):
            task = app.state.cache_maintenance_task
            assert task is not None, "startup must start the cache maintenance task"
            assert not task.done()

        assert task.done(), "shutdown must drain the cache maintenance task"
