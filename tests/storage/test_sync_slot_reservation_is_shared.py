"""A sync slot reserved by one store blocks the next store on the same DB."""

from __future__ import annotations

from pathlib import Path

from crawlutron.storage.coordination_sync_slots import CoordinationSyncSlotsStore


def test_an_unbounded_concurrency_reserves_without_a_cap(tmp_path: Path) -> None:
    """0 is the unbounded sentinel; a carried negative reads the same, never a brick."""
    db = tmp_path / "coord.db"
    store = CoordinationSyncSlotsStore(db)
    try:
        for bound in (0, -1, 0):
            assert store.reserve("test-caller", bound) is not None
        assert store.count_active("test-caller") == 0
    finally:
        store.close()


def test_second_store_is_refused_after_first_reserves(tmp_path: Path) -> None:
    """Two store instances over one DB cannot both hold the single slot."""
    db = tmp_path / "coord.db"
    first = CoordinationSyncSlotsStore(db)
    second = CoordinationSyncSlotsStore(db)
    try:
        assert first.reserve("test-caller", 1) is not None
        assert second.reserve("test-caller", 1) is None
    finally:
        first.close()
        second.close()
