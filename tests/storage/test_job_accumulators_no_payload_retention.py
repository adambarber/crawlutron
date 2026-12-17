"""The accumulator holds proof digests, never a decoded copy of the results table."""

from __future__ import annotations

import sys

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.storage.job_store import JobStatus
from tests._policy_factories import job_store as store_on

_BODY = "x" * 500


def _job_with_results(store, count: int) -> str:
    job = store.create("https://example.test/", CrawlPolicy())
    for i in range(count):
        job.results.append({"url": f"https://example.test/p{i}", "status": "success", "body": _BODY})
    store.save(job)
    return job.job_id


def _retained_bytes(value: object, seen: set[int] | None = None) -> int:
    """Deep size of an accumulator's cached attributes, without double counting."""
    if seen is None:
        seen = set()
    ident = id(value)
    if ident in seen:
        return 0
    seen.add(ident)
    total = sys.getsizeof(value)
    if isinstance(value, dict):
        for key, item in value.items():
            total += _retained_bytes(key, seen) + _retained_bytes(item, seen)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            total += _retained_bytes(item, seen)
    return total


def _holds_payload_rows(value: object, seen: set[int] | None = None) -> bool:
    """Whether any cache attribute retains a sequence of decoded row dicts."""
    if seen is None:
        seen = set()
    ident = id(value)
    if ident in seen:
        return False
    seen.add(ident)
    if isinstance(value, (list, tuple)):
        return any(isinstance(item, dict) and "url" in item for item in value) or any(
            _holds_payload_rows(item, seen) for item in value
        )
    if isinstance(value, dict):
        return any(_holds_payload_rows(item, seen) for item in value.values())
    return False


def _loaded_then_saved_accumulator_bytes(tmp_path, count: int):
    db = tmp_path / f"job-{count}.db"
    writer = store_on(db)
    reader = None
    try:
        job_id = _job_with_results(writer, count)
        reader = store_on(db)
        job = reader.load(job_id)
        assert job is not None and len(job.results) == count
        job.stats["total_crawled"] = count
        assert reader.save(job) is True
        accumulator = reader._accumulators
        payload_holder = _holds_payload_rows(vars(accumulator))
        size = _retained_bytes(vars(accumulator))
        return payload_holder, size
    finally:
        writer.close()
        if reader is not None:
            reader.close()


def test_a_saved_job_leaves_no_decoded_payload_list_in_the_accumulator(tmp_path):
    """RED on the retained table copy: _table_rows held every decoded page dict."""
    held, _size = _loaded_then_saved_accumulator_bytes(tmp_path, 40)
    assert held is False, "the accumulator retained a decoded payload list after the save"


def test_accumulator_retained_memory_does_not_scale_with_the_page_count(tmp_path):
    """Ten times the results must not mean ten times the cached accumulator memory."""
    _held_small, small = _loaded_then_saved_accumulator_bytes(tmp_path, 20)
    _held_large, large = _loaded_then_saved_accumulator_bytes(tmp_path, 200)
    assert large <= small + 4096, (
        f"accumulator cached memory grew with the results table: {small} -> {large} bytes"
    )


def test_terminal_transition_clears_the_accumulators_cached_entries(tmp_path):
    """A finished job's accumulator cache must not outlive its terminal status."""
    store = store_on(tmp_path / "jobs.db")
    try:
        job_id = _job_with_results(store, 30)
        assert store.set_status(job_id, JobStatus.COMPLETED, expected=JobStatus.PENDING) is True
        accumulator = store._accumulators
        assert job_id not in accumulator._content_digest
        assert all(key[0] != job_id for key in accumulator._saved_shape)
        assert job_id not in accumulator._saved_frontier
        assert job_id not in accumulator._own_version
        loaded = store.load(job_id)
        assert loaded is not None and len(loaded.results) == 30
    finally:
        store.close()
