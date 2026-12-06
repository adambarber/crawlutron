"""A sync slot reserved by one store blocks the next store on the same DB."""

from __future__ import annotations

from pathlib import Path

import pytest

from crawlutron.storage.coordination_sync_slots import CoordinationSyncSlotsStore


def test_an_unbounded_concurrency_reserves_without_a_cap(tmp_path: Path) -> None:
    """0 is the no-cap sentinel and reserves nothing; a carried negative refuses."""
    db = tmp_path / "coord.db"
    store = CoordinationSyncSlotsStore(db)
    try:
        assert store.reserve("test-caller", 0) == ""
        with pytest.raises(ValueError):
            store.reserve("test-caller", -1)
        assert store.reserve("test-caller", 0) == ""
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
