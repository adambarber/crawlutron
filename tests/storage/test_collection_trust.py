"""Collection trust: a save must trust the table, not process-local memory.

#314 F2: the C7 digest skips a save when the content matches what THIS
process last wrote; an out-of-band table change was never healed.
"""

from __future__ import annotations

import copy

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.storage.job_store import FrontierEntry, OrderedUrlSet
from tests._policy_factories import canonical
from tests._policy_factories import job_store as store_on

# Disjoint per collection: the load's cross-list identity merge drops a
# frontier entry whose URL is visited, so collections must not share URLs.
_COLLECTION_URLS = {
    "results": ("https://example.com/x1", "https://example.com/x2"),
    "visited": ("https://example.com/x3", "https://example.com/x4"),
    "frontier": ("https://example.com/x5", "https://example.com/x6"),
}


def _job_holding(store, collection: str, urls):
    """A job whose one named collection holds exactly ``urls``."""
    job = store.create("https://example.com/", CrawlPolicy())
    if collection == "results":
        job.results = [{"url": url, "status": "success"} for url in urls]
    elif collection == "visited":
        job.visited = OrderedUrlSet([canonical(url) for url in urls])
    else:
        job.frontier = [FrontierEntry(url=canonical(url), depth=0) for url in urls]
    return job


def _collection(state, name):
    if name == "results":
        return state.results
    if name == "visited":
        return set(state.visited)
    return state.frontier


def _raw_connection_clear_collection(db, job_id: str, collection: str) -> None:
    """Remove one child table's rows out of band without advancing the row fence."""
    import sqlite3

    from tests._store_leak_ledger import _forget_connection

    tables = {
        "results": "crawl_job_results",
        "visited": "crawl_job_visited",
        "frontier": "crawl_job_frontier",
    }
    conn = sqlite3.connect(db)
    conn.execute(f'DELETE FROM "{tables[collection]}" WHERE job_id = ?', (job_id,))
    conn.commit()
    conn.close()
    _forget_connection(conn)


def _raw_connection_save(db, job_id):
    """One out-of-band writer: raw sqlite3, no store lock, no snapshot law."""
    import sqlite3

    from tests._store_leak_ledger import _forget_connection

    conn = sqlite3.connect(db)
    conn.execute("UPDATE crawl_jobs SET stats = ? WHERE job_id = ?", ('{"total_crawled": 99}', job_id))
    conn.execute(
        'INSERT INTO "crawl_job_results" (job_id, seq, payload) VALUES (?, ?, ?)',
        (job_id, 1, '{"url": "https://example.com/p1", "status": "success"}'),
    )
    conn.commit()
    conn.close()
    # The close on this worker thread IS recorded (the tracked connection carries
    # its own record); dropping the entry is belt-and-braces against id-recycling.
    _forget_connection(conn)


@pytest.mark.parametrize("collection", ["results", "visited", "frontier"])
def test_a_stale_process_resyncs_out_of_band_collection_changes(tmp_path, collection):
    """A's skip must not fire when the exposed table holds different content.

    A saves [x, x]; an out-of-band writer clears that collection's table without
    moving the row fence; A re-saves its unchanged state and heals the table."""
    db = tmp_path / "jobs.db"
    store_a = store_on(db)
    job = _job_holding(store_a, collection, _COLLECTION_URLS[collection])
    store_a.save(job)

    _raw_connection_clear_collection(db, job.job_id, collection)
    assert store_a.save(job) is True

    healed = store_a.load(job.job_id)
    assert healed is not None
    assert _collection(healed, collection) == _collection(job, collection), (
        f"{collection}: the out-of-band change was never healed"
    )


def test_load_does_not_mix_row_and_collection_generations(tmp_path, monkeypatch):
    """A load returns one generation: row fields and collections as of one point.

    #314 F3: the row select released the lock before the collection reads; a save
    landing in between mixed a stale row with newer collections."""
    import threading

    from crawlutron.models.crawl_policy import CrawlPolicy

    db = tmp_path / "jobs.db"
    store = store_on(db)
    job = store.create("https://example.com/", CrawlPolicy())
    job.results = [{"url": "https://example.com/p0", "status": "success"}]
    store.save(job)

    # Park on a live seam (an accumulator read under the hold). The racing
    # writer is a RAW connection: a second JobStore would block on the hold.
    real_read_results = store._accumulators.read_results
    barrier = threading.Event()
    resumed = threading.Event()

    def parking_read_results(job_id):
        """Park after the row select; let a raw-connection save land first."""
        if not barrier.is_set():
            barrier.set()
            resumed.wait(5)
        return real_read_results(job_id)

    monkeypatch.setattr(store._accumulators, "read_results", parking_read_results)

    def sibling_save():
        if not barrier.wait(5):
            return
        _raw_connection_save(db, job.job_id)
        resumed.set()

    writer = threading.Thread(target=sibling_save)
    writer.start()
    loaded = store.load(job.job_id)
    writer.join()

    # One generation: the loaded stats row and results collection agree. A save
    # between row-select and collection-reads must not mix the two generations.
    assert loaded is not None
    mixed = loaded.stats.get("total_crawled") == 0 and len(loaded.results) == 2
    assert not mixed, "load mixed a stale row with newer collections"


# The save-skip digest is injective: distinct content never shares an identity.
# A non-finite float is projected (not refused) but TAGGED by type, so no collision.


def _digest(store, payload):
    """One persisted batch's content identity, through the store's own door."""
    return store._accumulators._digest(payload)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ([float("nan")], ["<non-finite: nan>"]),
        ([float("inf")], ["<non-finite: inf>"]),
        ([1], [True]),
        ([1], ["1"]),
        ([True], ["true"]),
        (None, "null"),
        (0, False),
        (1.5, "1.5"),
        ({"1": "a"}, {1: "a"}),
    ],
    ids=[
        "nan-vs-its-own-text",
        "inf-vs-its-own-text",
        "int-vs-bool",
        "int-vs-str",
        "bool-vs-str",
        "none-vs-str",
        "zero-vs-false",
        "float-vs-str",
        "str-key-vs-int-key",
    ],
)
def test_distinct_content_never_shares_a_digest(tmp_path, left, right):
    store = store_on(tmp_path / "jobs.db")
    try:
        assert _digest(store, left) != _digest(store, right)
    finally:
        store._conn.close()


@pytest.mark.parametrize(
    "payload",
    [
        [{"url": "https://example.test/", "status": "success", "depth": 2}],
        {"a": [1, 2.5, None, True], "b": {"c": "d"}},
        [float("inf"), float("-inf"), -0.0, 1e308],
    ],
    ids=["result-row", "nested", "non-finite-floats"],
)
def test_equal_structures_share_a_digest(tmp_path, payload):
    store = store_on(tmp_path / "jobs.db")
    try:
        clone = copy.deepcopy(payload)
        assert _digest(store, payload) == _digest(store, clone)
    finally:
        store._conn.close()


def test_a_nan_value_digests_the_same_every_time(tmp_path):
    """nan != nan, so a bare projection would never match itself: the tag must."""
    store = store_on(tmp_path / "jobs.db")
    try:
        assert _digest(store, [float("nan")]) == _digest(store, [float("nan")])
    finally:
        store._conn.close()


def test_a_job_holding_a_corrupt_result_resaves_instead_of_skipping(tmp_path):
    """The end-to-end bite: a corrupt payload must not be skipped as unchanged."""
    store = store_on(tmp_path / "jobs.db")
    try:
        job = store.create("https://example.test/", CrawlPolicy())
        job.results.append({"url": "https://example.test/a", "status": "success"})
        store.save(job)
        before = _digest(store, job.results)
        job.results[0] = {"url": "https://example.test/a", "status": "success", "weight": float("nan")}
        after = _digest(store, job.results)
        assert before != after, "a corrupt payload digested as unchanged: the skip keeps it"
    finally:
        store._conn.close()
