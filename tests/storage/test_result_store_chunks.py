"""Result-store retention: ordered chunks, total byte budget, prune and delete."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from crawlutron.models.json_value import JsonValue
from crawlutron.storage.result_store import (
    CrawlResultStore,
    PayloadTooLargeError,
    ResultOwnerCollisionError,
)
from tests._clocks import arrange_clock


def _chunk_rows(db_path) -> tuple[int, int]:
    with closing(sqlite3.connect(db_path)) as conn:
        count, size = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(payload)), 0) FROM result_chunks"
        ).fetchone()
    return int(count), int(size)


def test_result_store_total_budget_evicts_oldest_and_refuses_over_budget(tmp_path):
    db = tmp_path / "budget.db"
    store = CrawlResultStore(db, max_total_bytes=1000)
    try:
        payloads: dict[str, JsonValue] = {
            f"crawl_{i}": {"request_id": f"crawl_{i}", "results": [], "pad": "x" * 400} for i in range(3)
        }
        for request_id, payload in payloads.items():
            store.put(request_id, payload)
        assert store.get("crawl_0") is None
        assert store.get("crawl_1") == payloads["crawl_1"]
        assert store.get("crawl_2") == payloads["crawl_2"]
        _count, retained = _chunk_rows(db)
        assert retained <= 1000
        with closing(sqlite3.connect(db)) as conn:
            orphaned = conn.execute(
                "SELECT COUNT(*) FROM result_chunks WHERE request_id NOT IN (SELECT request_id FROM results)"
            ).fetchone()[0]
        assert orphaned == 0

        with pytest.raises(PayloadTooLargeError):
            store.put("huge", {"request_id": "huge", "pad": "y" * 2000})
        assert store.get("huge") is None
    finally:
        store.close()


def test_result_store_max_entries_counts_responses_not_chunks(tmp_path):
    db = tmp_path / "entries.db"
    store = CrawlResultStore(db, max_entries=2, max_total_bytes=10_000_000)
    try:
        for i in range(3):
            store.put(f"crawl_{i}", {"request_id": f"crawl_{i}", "pad": "x" * 600_000})
        assert store.get("crawl_0") is None
        assert store.get("crawl_1") is not None and store.get("crawl_2") is not None
        chunks, _size = _chunk_rows(db)
        assert chunks > 2
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM results").fetchone()[0] == 2
    finally:
        store.close()


def test_result_store_delete_and_prune_remove_chunks(tmp_path):
    db = tmp_path / "gc.db"
    state, clock = arrange_clock()
    store = CrawlResultStore(db, ttl_seconds=10, clock=clock, max_total_bytes=1_000_000)
    try:
        big: JsonValue = {"request_id": "big", "results": [], "pad": "z" * 400_000}
        store.put("big", big)
        assert store.delete("big") is True
        assert _chunk_rows(db) == (0, 0)
        store.put("expired", big)
        state["now"] += 11
        assert store.prune_expired() == 1
        assert _chunk_rows(db) == (0, 0)
    finally:
        store.close()


def test_staged_result_is_invisible_until_promoted_and_discard_is_atomic(tmp_path):
    """Stage/discard fence: a staged payload never answers at the final request id."""
    db = tmp_path / "staged.db"
    store = CrawlResultStore(db, max_total_bytes=100_000)
    try:
        store.put_staged("r1", {"request_id": "r1", "v": 1}, owner="caller", claim_token="claim-a")
        assert store.get("r1") is None
        assert store.promote_staged("r1", owner="caller", claim_token="claim-a") is True
        assert store.get("r1") == {"request_id": "r1", "v": 1}
        assert store.promote_staged("r1", owner="caller", claim_token="claim-a") is False
        store.put_staged("r1", {"request_id": "r1", "v": 2}, owner="caller", claim_token="claim-b")
        assert store.discard_staged("r1", claim_token="claim-b") is True
        assert store.get("r1") == {"request_id": "r1", "v": 1}
        assert store.discard_staged("r1", claim_token="claim-b") is False
    finally:
        store.close()


def test_staged_promote_refuses_a_foreign_owner_and_keeps_both_rows(tmp_path):
    db = tmp_path / "owner.db"
    store = CrawlResultStore(db, max_total_bytes=100_000)
    try:
        store.put("r1", {"request_id": "r1", "v": 1}, owner="owner-a")
        with pytest.raises(ResultOwnerCollisionError, match="already stored by owner"):
            store.put_staged("r1", {"request_id": "r1", "v": 2}, owner="owner-b", claim_token="claim-b")
        assert store.get_for_caller("r1", "owner-a") == {"request_id": "r1", "v": 1}
        store.put_staged("r2", {"request_id": "r2", "v": 3}, owner="owner-b", claim_token="claim-b")
        store.put("r2", {"request_id": "r2", "v": 4}, owner="owner-a")
        with pytest.raises(ResultOwnerCollisionError, match="already stored by owner"):
            store.promote_staged("r2", owner="owner-b", claim_token="claim-b")
        assert store.get_for_caller("r2", "owner-a") == {"request_id": "r2", "v": 4}
    finally:
        store.close()


def test_incremental_eviction_replaces_overwrites_and_tracks_external_changes(tmp_path):
    """Overwrite, delete, prune and a sibling connection keep the byte budget honest."""
    db = tmp_path / "incremental.db"
    clock = {"now": 100.0}
    first = CrawlResultStore(db, ttl_seconds=100.0, max_total_bytes=1400, clock=lambda: clock["now"])
    second = CrawlResultStore(db, ttl_seconds=100.0, max_total_bytes=1400, clock=lambda: clock["now"])
    try:
        first.put("a", {"request_id": "a", "pad": "x" * 400})
        first.put("a", {"request_id": "a", "pad": "y" * 700})
        assert first.get("a") is not None
        first.put("b", {"request_id": "b", "pad": "z" * 400})
        second.put("c", {"request_id": "c", "pad": "w" * 400})
        first.put("d", {"request_id": "d", "pad": "q" * 400})
        _count, retained = _chunk_rows(db)
        assert retained <= 1400
        assert first.delete("d") is True
        clock["now"] += 101
        assert first.prune_expired() >= 1
        assert _chunk_rows(db) == (0, 0)
    finally:
        first.close()
        second.close()


def _pair_row(db_path, query: str) -> tuple[int, int]:
    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(query).fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


def _totals_row(db_path) -> tuple[int, int]:
    return _pair_row(db_path, "SELECT total_bytes, entry_count FROM result_totals WHERE id = 1")


def _recomputed_retained(db_path) -> tuple[int, int]:
    return _pair_row(
        db_path,
        "SELECT COALESCE(SUM(CASE WHEN LENGTH(r.payload) > 0 THEN LENGTH(r.payload) "
        "ELSE COALESCE((SELECT SUM(LENGTH(c.payload)) FROM result_chunks c "
        "WHERE c.request_id = r.request_id), 0) END), 0), COUNT(*) FROM results r",
    )


def test_promote_staged_refuses_owner_mismatch_on_the_staged_row(tmp_path):
    """The staging row's own owner is fenced before any promotion move."""
    db = tmp_path / "owner-stage.db"
    store = CrawlResultStore(db, max_total_bytes=100_000)
    try:
        store.put_staged("r_owner", {"request_id": "r_owner", "v": 1}, owner="owner-b", claim_token="tok")
        with pytest.raises(ResultOwnerCollisionError, match="already stored by owner"):
            store.promote_staged("r_owner", owner="owner-a", claim_token="tok")
        assert store.get("r_owner") is None
        assert store.promote_staged("r_owner", owner="owner-b", claim_token="tok") is True
        assert store.get("r_owner") == {"request_id": "r_owner", "v": 1}
        assert _totals_row(db) == _recomputed_retained(db)
    finally:
        store.close()


def test_promote_staged_replaces_an_existing_same_owner_final_row(tmp_path):
    """Promoting over the same owner's final row replaces it without double-counting."""
    db = tmp_path / "same-owner.db"
    store = CrawlResultStore(db, max_total_bytes=100_000)
    try:
        store.put("r_same", {"request_id": "r_same", "v": 1}, owner="caller")
        store.put_staged("r_same", {"request_id": "r_same", "v": 2}, owner="caller", claim_token="claim-same")
        assert store.promote_staged("r_same", owner="caller", claim_token="claim-same") is True
        assert store.get_for_caller("r_same", "caller") == {"request_id": "r_same", "v": 2}
        assert _totals_row(db) == _recomputed_retained(db)
        assert _totals_row(db)[1] == 1
    finally:
        store.close()


def test_shared_totals_stay_consistent_across_connections_and_unrelated_commits(tmp_path):
    """Shared totals are transactional state, not a per-connection data_version cache."""
    from crawlutron.storage.coordination_counters import CoordinationCounters

    db = tmp_path / "shared-totals.db"
    clock = {"now": 100.0}
    first = CrawlResultStore(db, ttl_seconds=100.0, max_total_bytes=100_000, clock=lambda: clock["now"])
    second = CrawlResultStore(db, ttl_seconds=100.0, max_total_bytes=100_000, clock=lambda: clock["now"])
    counters = CoordinationCounters(db)
    try:
        assert not hasattr(first, "_sizes") and not hasattr(first, "_size_version")
        first.put("a", {"request_id": "a", "pad": "x" * 400}, owner="caller")
        counters.add("unrelated", 1.0)
        second.put("b", {"request_id": "b", "pad": "y" * 400}, owner="caller")
        assert _totals_row(db) == _recomputed_retained(db)
        assert _totals_row(db)[1] == 2
        second.delete("a")
        assert _totals_row(db) == _recomputed_retained(db)
        clock["now"] += 101
        assert second.prune_expired() == 1
        assert _totals_row(db) == (0, 0)
    finally:
        counters.close()
        second.close()
        first.close()


def test_retention_queries_use_the_stored_at_index(tmp_path):
    """Eviction and TTL scans walk the declared stored_at index, not a table scan."""
    db = tmp_path / "indexed.db"
    store = CrawlResultStore(db)
    store.close()
    with closing(sqlite3.connect(db)) as conn:
        evict_plan = " ".join(
            str(row[3])
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT request_id FROM results ORDER BY stored_at ASC, rowid ASC LIMIT 1"
            )
        )
        purge_plan = " ".join(
            str(row[3])
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT request_id FROM results WHERE stored_at < ?", (1.0,)
            )
        )
    assert "results_stored_at" in evict_plan and "TEMP B-TREE" not in evict_plan
    assert "results_stored_at" in purge_plan


def test_staged_rows_are_hidden_from_pages_and_counts(tmp_path):
    """A staged row occupies storage under its fence but is not a retained response."""
    db = tmp_path / "hidden-stage.db"
    store = CrawlResultStore(db, max_total_bytes=100_000)
    try:
        store.put_staged("r_hidden", {"request_id": "r_hidden", "v": 1}, owner="caller", claim_token="tok")
        assert store.payloads_page(limit=10) == []
        assert store.retained_count() == 0
        assert store.retained_count(owner="caller") == 0
        assert store.promote_staged("r_hidden", owner="caller", claim_token="tok") is True
        assert store.retained_count() == 1
        assert len(store.payloads_page(limit=10)) == 1
    finally:
        store.close()


def test_prune_expired_reclaims_a_stale_staged_row_and_its_bytes(tmp_path):
    """A crashed stage is cleaned by the TTL sweep and releases its retained bytes."""
    db = tmp_path / "stale-stage.db"
    state, clock = arrange_clock()
    store = CrawlResultStore(db, ttl_seconds=10, clock=clock, max_total_bytes=100_000)
    try:
        store.put_staged(
            "crashed", {"request_id": "crashed", "pad": "z" * 400}, owner="caller", claim_token="tok"
        )
        assert _totals_row(db)[1] == 1
        state["now"] += 11
        assert store.prune_expired() == 1
        assert _totals_row(db) == (0, 0)
        assert _chunk_rows(db) == (0, 0)
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM results").fetchone()[0] == 0
    finally:
        store.close()


def test_deleting_a_missing_row_leaves_totals_unchanged(tmp_path):
    db = tmp_path / "missing.db"
    store = CrawlResultStore(db, max_total_bytes=100_000)
    try:
        store.put("present", {"request_id": "present", "v": 1})
        before = _totals_row(db)
        assert store.delete("absent") is False
        assert _totals_row(db) == before
    finally:
        store.close()
