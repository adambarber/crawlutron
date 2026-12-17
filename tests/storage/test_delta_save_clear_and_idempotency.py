"""Delta-mode saves clear pending lists and never re-append on a resave."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.storage.job_store import OrderedUrlSet
from tests._policy_factories import canonical

_ROOT = "https://delta-save.test/"
_SEED = f"{_ROOT}seed"
_NEXT = f"{_ROOT}next"


def _table_counts(db_path, job_id: str) -> tuple[int, int]:
    with closing(sqlite3.connect(db_path)) as conn:
        results = conn.execute(
            'SELECT count(*) FROM "crawl_job_results" WHERE job_id = ?', (job_id,)
        ).fetchone()[0]
        visited = conn.execute(
            'SELECT count(*) FROM "crawl_job_visited" WHERE job_id = ?', (job_id,)
        ).fetchone()[0]
    return int(results), int(visited)


def _new_seeded_job(job_store):
    job = job_store.create(_ROOT, CrawlPolicy())
    job.results = [{"url": _SEED, "status": "success"}]
    job.visited = OrderedUrlSet([canonical(_SEED)])
    return job


def _seeded_then_delta(job_store):
    job = _new_seeded_job(job_store)
    assert job_store.save(job) is True
    state = job_store.reload_state(job.job_id)
    assert state is not None
    assert state.collections_delta is True
    assert state.visited_total == 1
    return job, state


def _append_next(state) -> None:
    state.results.append({"url": _NEXT, "status": "success"})
    state.visited.add(canonical(_NEXT))


def _assert_result_urls(store, job_id: str, expected: list[str]):
    loaded = store.load(job_id)
    assert loaded is not None
    assert [row["url"] for row in loaded.results] == expected
    return loaded


def test_delta_save_clears_pending_lists_and_advances_counts(job_store):
    job, state = _seeded_then_delta(job_store)
    _append_next(state)
    assert state.visited_count() == 2

    assert job_store.save(state) is True

    assert state.results == []
    assert len(state.visited) == 0
    assert state.visited_total == 2
    assert state.visited_count() == 2
    assert _table_counts(job_store.db_path, job.job_id) == (2, 2)
    loaded = _assert_result_urls(job_store, job.job_id, [_SEED, _NEXT])
    assert set(loaded.visited) == {canonical(_SEED), canonical(_NEXT)}


def test_delta_resave_is_idempotent_and_keeps_row_order(job_store):
    job, state = _seeded_then_delta(job_store)
    _append_next(state)
    assert job_store.save(state) is True
    assert _table_counts(job_store.db_path, job.job_id) == (2, 2)

    assert job_store.save(state) is True

    assert _table_counts(job_store.db_path, job.job_id) == (2, 2)
    _assert_result_urls(job_store, job.job_id, [_SEED, _NEXT])


def test_non_delta_save_keeps_the_live_lists(job_store):
    job = _new_seeded_job(job_store)

    assert job_store.save(job) is True

    assert job.results == [{"url": _SEED, "status": "success"}]
    assert list(job.visited) == [canonical(_SEED)]


def test_refused_delta_save_keeps_pending_lists(job_store):
    job, state = _seeded_then_delta(job_store)
    sibling = job_store.reload_state(job.job_id)
    assert sibling is not None
    sibling.stats["total_crawled"] = 7
    assert job_store.save(sibling) is True

    _append_next(state)
    assert job_store.save(state) is False

    assert state.results == [{"url": _NEXT, "status": "success"}]
    assert list(state.visited) == [canonical(_NEXT)]
    assert state.visited_total == 1
    assert _table_counts(job_store.db_path, job.job_id) == (1, 1)
