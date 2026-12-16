"""``ContentCache.aset`` keeps the freshness mirror in step with the disk entry."""

from __future__ import annotations

from tests._cache_fixtures import counting_entry_reads
from tests._clocks import clocked_cache


async def test_aset_then_cached_at_of_answers_the_new_pair_from_the_mirror(tmp_path, monkeypatch) -> None:
    """Kills an ``aset`` that never updates ``_index_cached_at``: the mirror is stale or cold."""
    cache, clock = clocked_cache(str(tmp_path / "mirror"), default_ttl=1000, clock_start=1234.5)
    await cache.aset("k", {"v": 1})
    with counting_entry_reads(monkeypatch, cache, "k") as reads:
        assert cache.cached_at_of("k") == 1234.5
        assert reads == [0], "cached_at_of fell through to the disk envelope after aset"

    clock[0] = 1500.0
    await cache.aset("k", {"v": 2})
    with counting_entry_reads(monkeypatch, cache, "k") as reads:
        assert cache.cached_at_of("k") == 1500.0
        assert reads == [0], "cached_at_of answered from a stale mirror entry"
