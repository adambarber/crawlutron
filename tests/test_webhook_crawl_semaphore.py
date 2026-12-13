"""The webhook-crawl semaphore: one holder per width and loop, nobody stranded.

A semaphore's waiters belong to the loop that parked them, so a rebuild under a
holder with permits taken strands them; these rows pin the holder's identity.
"""

from __future__ import annotations

import asyncio

import pytest

import crawlutron.runtime.resource_budget as rb
from crawlutron.config.settings import CrawlerSettings
from tests._resource_caps_harness import GIB, drained_width, host, semaphore_width


def test_the_async_crawl_semaphore_uses_the_derived_width(monkeypatch: pytest.MonkeyPatch) -> None:
    """The width must reach the live semaphore, not only the helper."""
    from crawlutron.service import async_crawl_runner as runner

    host(monkeypatch, cpus=32.0, ram=64 * GIB)
    monkeypatch.delenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", raising=False)
    import types

    # Deliberate double: this row proves the width path reads the cached home, not the settings surface.
    monkeypatch.setattr(runner, "get_cached_settings", lambda: types.SimpleNamespace(global_concurrency=8))
    assert semaphore_width(runner) == rb.derived_webhook_concurrency(8) == 8


def test_an_explicit_webhook_width_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    """The escape hatch overrides the derivation, as documented."""
    from crawlutron.service import async_crawl_runner as runner

    host(monkeypatch, cpus=32.0, ram=64 * GIB)
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "2")
    assert semaphore_width(runner) == 2


def test_a_held_settings_object_decides_the_semaphore_width(monkeypatch: pytest.MonkeyPatch) -> None:
    """On one loop a held object gets its own width; the cache is only the fallback."""
    import types

    from crawlutron.service import async_crawl_runner as runner

    host(monkeypatch, cpus=32.0, ram=64 * GIB)
    monkeypatch.delenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", raising=False)
    # Deliberate double: the fallback arm must read the cached home, and no other field.
    monkeypatch.setattr(runner, "get_cached_settings", lambda: types.SimpleNamespace(global_concurrency=1))
    held = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "8"})

    async def _widths_on_one_loop() -> tuple[int, int]:
        cached = runner.async_crawl_semaphore()
        from_held = runner.async_crawl_semaphore(held)
        return await drained_width(cached), await drained_width(from_held)

    cached_width, held_width = asyncio.run(_widths_on_one_loop())
    assert cached_width == 1
    assert held_width == rb.derived_webhook_concurrency(8) == 8


def test_two_widths_on_one_loop_never_over_admit_or_strand_a_waiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each width owns its semaphore: the other width's arrival rebuilds nothing.

    Killer mutant: one holder rebuilt on a width change -- the second width abandons
    the first semaphore, a held permit is lost from the count and the waiter strands.
    """
    from crawlutron.service import async_crawl_runner as runner

    host(monkeypatch, cpus=32.0, ram=64 * GIB)
    monkeypatch.delenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", raising=False)
    narrow = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "1"})
    wide = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "4"})

    async def _two_widths() -> None:
        narrow_slot = runner.async_crawl_semaphore(narrow)
        await narrow_slot.acquire()
        waiter = asyncio.gather(narrow_slot.acquire())
        await asyncio.sleep(0)
        assert not waiter.done(), "the narrowed width admitted two before any release"
        assert await drained_width(runner.async_crawl_semaphore(wide)) == 4
        same = runner.async_crawl_semaphore(narrow)
        assert same is narrow_slot, "a width change abandoned the semaphore its waiter queued on"
        in_flight = 1 + await drained_width(same)
        assert in_flight == 1, f"two widths on one loop admitted {in_flight} at width 1"
        narrow_slot.release()
        assert await waiter == [True], "the width's own release did not wake the waiter on its semaphore"

    asyncio.run(_two_widths())


def test_the_crawl_slot_hands_the_crawl_settings_to_the_semaphore(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner's slot door forwards the crawl's own settings, so a DI-injected
    width reaches admission instead of the process cache's stale one."""
    from crawlutron.models.crawl_request import CrawlRequest
    from crawlutron.service import async_crawl_runner as runner

    seen: list[object] = []

    def _spy(crawl_settings=None) -> asyncio.Semaphore:
        seen.append(crawl_settings)
        return asyncio.Semaphore(1)

    monkeypatch.setattr(runner, "async_crawl_semaphore", _spy)
    held = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "8"})

    async def _take() -> int:
        async with runner.acquire_crawl_slot(CrawlRequest(url="http://probe.example/"), held) as slot:
            assert await drained_width(slot) == 0, "the door did not hold the one permit for its body"
        return await drained_width(slot)

    available = asyncio.run(_take())
    assert seen == [held], "the slot door ignored the crawl's held settings"
    assert seen[0] is held, f"a look-alike settings object reached the semaphore: {seen[0]!r}"
    assert available == 1, f"the slot door leaked the permit it acquired: {available} of 1 left"


def test_a_second_live_loop_never_evicts_the_first_loops_holder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two live loops at one width own two semaphores; neither is rebuilt under the other.

    Killer mutant: key holders by width alone -- the second loop's request overwrites the
    map entry, and the first loop's next call hands back a freshly built semaphore.
    """
    from crawlutron.service import async_crawl_runner as runner

    host(monkeypatch, cpus=32.0, ram=64 * GIB)
    monkeypatch.delenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", raising=False)
    narrow = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "1"})

    async def _slot() -> asyncio.Semaphore:
        return runner.async_crawl_semaphore(narrow)

    first = asyncio.new_event_loop()
    second = asyncio.new_event_loop()
    try:
        first_slot = first.run_until_complete(_slot())
        second_slot = second.run_until_complete(_slot())
        assert second_slot is not first_slot, "two loops shared one width's semaphore"
        again = first.run_until_complete(_slot())
        assert again is first_slot, "another live loop's request evicted this loop's holder"
    finally:
        first.close()
        second.close()

    # A closed loop's holder can never wake a waiter: the next request on any loop prunes it.
    assert asyncio.run(_slot()) is not first_slot
