"""Job store: serialization, concurrency, purge and lifecycle edges."""

import datetime
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from crawlutron.admission.policy import read_policy
from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, JobStatus, OrderedUrlSet
from crawlutron.storage.safe_db import StorageBusy, StoreClosed
from tests._job_harnesses import (
    frontier,
    loaded_job,
    make_job_store,
    raw_job_row,
    seed_frontier,
    write_row_policy,
)
from tests._lock_scope_walks import calls_inside_self_lock
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical, deployment_tier, job_store


def test_jobstore_create_and_load(job_store):
    job = job_store.create("http://example.com/", {"strategies": ["HTTP_DECLARED_CRAWLER"]})

    assert job.job_id
    assert job.root_url == "http://example.com/"
    assert job.status == JobStatus.PENDING
    assert job.frontier == [FrontierEntry(url=canonical("http://example.com/"), depth=0)]
    assert job.visited == {}

    loaded = job_store.load(job.job_id)
    assert loaded is not None
    assert loaded.job_id == job.job_id
    assert loaded.root_url == job.root_url
    assert loaded.status == JobStatus.PENDING
    assert loaded.frontier == job.frontier


def test_jobstore_save_updates_state(job_store):
    job = job_store.create("http://example.com/", CrawlPolicy())
    seed_frontier(job, frontier(["http://example.com/page2"]))
    job.visited = OrderedUrlSet([canonical("http://example.com/")])
    job.results = [{"url": "http://example.com/", "status": "success"}]
    job.stats = {"total_discovered": 2, "total_crawled": 1, "total_failed": 0}
    job_store.save(job)

    loaded = job_store.load(job.job_id)
    # DATA plane flows through save...
    assert loaded.frontier == [FrontierEntry(url=canonical("http://example.com/page2"), depth=0)]
    assert loaded.visited == {canonical("http://example.com/")}
    assert len(loaded.results) == 1
    assert loaded.stats["total_crawled"] == 1
    # ...but the STATUS plane moves only via set_status ().
    assert loaded.status == JobStatus.PENDING
    assert job_store.set_status(job.job_id, JobStatus.RUNNING, expected=JobStatus.PENDING)
    assert job_store.load(job.job_id).status == JobStatus.RUNNING


def test_jobstore_list_jobs(job_store):
    job1 = job_store.create("http://site1.com/", CrawlPolicy())
    job2 = job_store.create("http://site2.com/", CrawlPolicy())
    job_store.set_status(job2.job_id, JobStatus.RUNNING, expected=JobStatus.PENDING)
    job_store.save(job2)

    jobs = job_store.list_jobs()
    assert len(jobs) == 2
    # Sorted by created_at desc
    assert jobs[0]["job_id"] == job2.job_id
    assert jobs[1]["job_id"] == job1.job_id
    assert jobs[0]["status"] == "running"
    assert jobs[1]["status"] == "pending"


def test_jobstore_delete(job_store):
    job = job_store.create("http://example.com/", CrawlPolicy())
    assert job_store.delete(job.job_id) is True
    assert job_store.load(job.job_id) is None
    assert job_store.delete(job.job_id) is False  # already deleted


def test_jobstore_load_missing_returns_none(job_store):
    assert job_store.load("nonexistent") is None


def test_crawljobstate_serialization(job_store):
    store = job_store
    job = CrawlJobState(
        job_id="test123",
        root_url="http://example.com/",
        policy=read_policy({"strategies": ["HTTP_DECLARED_CRAWLER"]}),
        status=JobStatus.RUNNING,
        frontier=frontier(["http://example.com/a", "http://example.com/b"]),
        visited=OrderedUrlSet([canonical("http://example.com/")]),
        results=[{"url": "http://example.com/", "status": "success"}],
        stats={"total_discovered": 3, "total_crawled": 1, "total_failed": 0},
    )
    store.save(job)

    # The store round trip is the boundary production uses; a serializer with
    # no production caller is not a round trip, it is a second answer.
    loaded = store.load(job.job_id)
    assert loaded is not None
    assert loaded.job_id == "test123"
    assert loaded.status == JobStatus.RUNNING
    assert loaded.frontier == [
        FrontierEntry(url=canonical("http://example.com/a"), depth=0),
        FrontierEntry(url=canonical("http://example.com/b"), depth=0),
    ]
    assert loaded.visited == {canonical("http://example.com/")}
    assert len(loaded.results) == 1


def test_create_returns_full_uuid_hex():
    """Job IDs must not be short brute-forceable suffixes."""
    store = job_store(":memory:", policy=UNRESTRICTED_HOST_POLICY)
    job = store.create("https://example.com/", CrawlPolicy())
    assert len(job.job_id) == 32
    assert all(c in "0123456789abcdef" for c in job.job_id)
    loaded = store.load(job.job_id)
    assert loaded is not None
    assert loaded.job_id == job.job_id


def test_ids_are_unique():
    store = job_store(":memory:", policy=UNRESTRICTED_HOST_POLICY)
    ids = {store.create("https://example.com/", CrawlPolicy()).job_id for _ in range(50)}
    assert len(ids) == 50


class TestJobStoreLifecycle:
    def test_job_store_update(self, tmp_path):
        store = make_job_store(tmp_path)
        job = store.create("http://example.com/", CrawlPolicy())
        store.save(job)
        updated = store.load(job.job_id)
        assert (updated) is not None

    def test_job_store_delete(self, tmp_path):
        store = make_job_store(tmp_path)
        job = store.create("http://example.com/", CrawlPolicy())
        deleted = store.delete(job.job_id)
        assert deleted
        assert (store.load(job.job_id)) is None
        deleted = store.delete(job.job_id)
        assert not (deleted)

    def test_checkpoint_truncates_the_wal_through_the_public_door(self, tmp_path):
        """The store owns the WAL truncation: its door takes the lock and the connection."""
        store = make_job_store(tmp_path)
        wal = tmp_path / "jobs.db-wal"
        try:
            store.create("http://example.com/", CrawlPolicy())
            assert wal.exists() and wal.stat().st_size > 0, "a write must leave frames in the WAL"
            verdict = store.checkpoint()
            assert verdict[0] == 0 and verdict[1] == verdict[2], verdict
            assert wal.stat().st_size == 0, "the checkpoint must truncate the WAL"
        finally:
            store.close()

    def test_checkpoint_refuses_rather_than_swallowing_a_busy_wal(self, tmp_path):
        """A reader holds the log open: the PRAGMA's busy row must surface as StorageBusy."""
        store = make_job_store(tmp_path)
        try:
            store.create("http://example.com/", CrawlPolicy())
            store._conn.execute("PRAGMA busy_timeout=0")
            with closing(sqlite3.connect(store.db_path)) as reader:
                reader.execute("BEGIN")
                reader.execute("SELECT count(*) FROM crawl_jobs").fetchone()
                try:
                    with pytest.raises(StorageBusy, match="busy=1"):
                        store.checkpoint()
                finally:
                    reader.execute("ROLLBACK")
            assert store.checkpoint()[0] == 0
        finally:
            store.close()


def _store(tmp_path=None):
    # Use in-memory SQLite to avoid disk I/O and lock contention (speed).
    return job_store(":memory:", policy=UNRESTRICTED_HOST_POLICY)


def test_jobstore_has_concurrency_guard():
    store = _store()
    # A lock must guard all connection use.
    assert hasattr(store, "_lock")
    lock = store._lock
    assert hasattr(lock, "acquire") and hasattr(lock, "release")
    # It must actually be usable as a mutex.
    assert lock.acquire()
    lock.release()
    # SQLite must wait for the write lock rather than failing immediately
    # (covered behaviorally by test_jobstore_concurrent_writes_do_not_raise_locked).


def test_jobstore_concurrent_writes_do_not_raise_locked():
    store = _store()
    errors = []

    def worker(i):
        try:
            job = store.create(f"http://example.com/{i}", CrawlPolicy())
            store.save(job)
            store.load(job.job_id)
            store.delete(job.job_id)
        except Exception as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=16) as ex:
        list(ex.map(worker, range(200)))

    locked = [e for e in errors if isinstance(e, sqlite3.OperationalError)]
    assert not locked, f"concurrent writes raised OperationalError: {locked[:3]}"
    assert not errors, f"unexpected errors: {errors[:3]}"


def _store_test_job_store_serialization(tmp_path):
    return make_job_store(tmp_path)


def test_save_survives_non_serializable_results(tmp_path):
    store = _store_test_job_store_serialization(tmp_path)
    job = store.create("http://example.com/", {"strategies": ["HTTP_DECLARED_CRAWLER"]})
    # Results contain non-JSON-native types (datetime, bytes, set)
    job.results = [
        {"ts": datetime.datetime(2020, 1, 1, 12, 0, 0), "raw": b"\x00\x01binary", "tags": {1, 2, 3}},
    ]
    # Must not raise TypeError.
    store.save(job)
    loaded = store.load(job.job_id)
    assert loaded is not None
    # Values are safely stringified, not lost.
    assert loaded.results[0]["ts"] == "2020-01-01T12:00:00"
    assert isinstance(loaded.results[0]["tags"], list)


class TestJobStoreEdges:
    """Cover remaining branches in job_store.py"""

    def test_job_store_load_exception(self, tmp_path):
        store = make_job_store(tmp_path)
        conn = sqlite3.connect(str(store.db_path))
        conn.execute("DROP TABLE IF EXISTS jobs")
        conn.commit()
        conn.close()
        result = store.load("nonexistent")
        assert (result) is None

    def test_job_store_close(self, tmp_path):
        """A closed store refuses operations; a second close is safe."""
        store = make_job_store(tmp_path)
        store.close()
        store.close()  # closing twice is safe
        try:
            store.load("anything")
        except StoreClosed:
            # Contract change: closed-store read raises StoreClosed (not
            # sqlite3.ProgrammingError) through _exec — stated, not masked (#1054).
            pass
        else:
            raise AssertionError("a closed job store must refuse operations")


def test_a_bare_text_frontier_element_is_not_an_entry(tmp_path):
    """The shape forgiveness is gone: the write side emits entry rows only.

    A queue row carrying an unusable url (only possible from a foreign writer)
    reads as nothing, fail-closed, instead of re-deriving an undeclared shape.
    """
    store = make_job_store(tmp_path)
    root = "https://example.test/root"
    job = store.create(root, {"limits": {"max_depth": 2}})
    with raw_job_row(store) as connection:
        connection.execute('DELETE FROM "crawl_job_frontier" WHERE job_id = ?', (job.job_id,))
        connection.execute(
            'INSERT INTO "crawl_job_frontier" (job_id, url, pos, depth) VALUES (?, ?, ?, ?)',
            (job.job_id, "", 99, 0),
        )
        connection.execute(
            "UPDATE crawl_jobs SET in_flight = ? WHERE job_id = ?",
            (json.dumps([root]), job.job_id),
        )

    loaded = loaded_job(store, job.job_id)

    assert loaded.frontier == [], "a bare url must not be read as a frontier entry"
    assert loaded.in_flight == [], "bare text must not be read as an in-flight entry"


def test_create_canonicalizes_root_and_initial_frontier(tmp_path):
    store = make_job_store(tmp_path)
    job = store.create("HTTPS://Example.test:443/", CrawlPolicy())
    loaded = loaded_job(store, job.job_id)

    assert loaded.root_url == "https://example.test/"
    assert loaded.frontier == [FrontierEntry(url=canonical("https://example.test/"), depth=0)]


def test_load_resolves_unreadable_policy_to_the_declared_defaults(tmp_path):
    """A stored policy that cannot be read must not become a permissive one.

    This used to sanitize a corrupt row to ``{}``, which read as
    ``respect_robots=False``; unreadable now means the model's defaults.
    """
    store = make_job_store(tmp_path)
    for policy_json in ('["corrupt"]', '{"limits":"corrupt","scope":null}', '"not even a mapping"'):
        job = store.create("https://example.test/root", CrawlPolicy())
        write_row_policy(store, job.job_id, policy_json)

        loaded = loaded_job(store, job.job_id)
        limits = read_policy(loaded.policy).limits

        assert limits.respect_robots is True, policy_json
        assert limits.timeout_seconds == CrawlerSettings.from_mapping({}).default_timeout_seconds


def test_load_honors_an_explicitly_disabled_robots_limit(tmp_path):
    """A readable policy that opts out of robots.txt must keep opting out.

    Resolution to defaults is for unreadable input; upgrading a caller's
    stated opt-out would make the opt-out untestable.
    """
    store = make_job_store(tmp_path)
    job = store.create("https://example.test/root", CrawlPolicy())
    write_row_policy(store, job.job_id, '{"limits":{"respect_robots":false}}')

    loaded = store.load(job.job_id)
    assert loaded is not None, "the row just written must load back"
    limits = read_policy(loaded.policy).limits

    assert limits.respect_robots is False
    assert limits.timeout_seconds == CrawlerSettings.from_mapping({}).default_timeout_seconds


def test_normalize_frontier_keeps_shallowest_duplicate_depth(tmp_path):
    store = make_job_store(tmp_path)
    job = store.create("https://example.test/root", {"limits": {"max_depth": 4}})
    seed_frontier(
        job,
        [
            FrontierEntry(canonical("https://example.test/child"), 4),
            FrontierEntry(canonical("https://example.test/child?utm_source=test"), 1),
        ],
    )
    store.save(job)

    loaded = store.load(job.job_id)

    assert loaded is not None
    assert loaded.frontier == [FrontierEntry(canonical("https://example.test/child"), 1)]


def test_cross_list_duplicate_keeps_shallowest_depth():
    """A URL in both lists folds to in_flight at the frontier's shallower depth.

    Locked at ``row_to_state``, the walk a real load runs."""
    import sqlite3

    from crawlutron.storage.job_store import FrontierEntry
    from crawlutron.storage.job_store_read import row_to_state

    connection = sqlite3.connect("file:crosslist?mode=memory&cache=shared", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute(
        "CREATE TABLE crawl_jobs (job_id TEXT, kind TEXT, owner TEXT, root_url TEXT, policy TEXT,"
        " status TEXT, frontier TEXT, created_at REAL, updated_at REAL, error TEXT, stats TEXT,"
        " in_flight TEXT, transient_retries TEXT)"
    )
    row_values = (
        "cross-list",
        "whole_site",
        "",
        "https://example.test/root",
        json.dumps({"limits": {"max_depth": 4}}),
        "running",
        json.dumps([{"url": "https://example.test/child", "depth": 1}]),
        1.0,
        1.0,
        None,
        "{}",
        json.dumps([{"url": "https://example.test/child", "depth": 3}]),
        "{}",
    )
    connection.execute("INSERT INTO crawl_jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row_values)
    loaded = row_to_state(
        connection.execute("SELECT * FROM crawl_jobs").fetchone(),
        visited=[],
        results=[],
        # The queue's read (#547): the frontier row the fold consults, in the
        # declared dict shape read_frontier returns.
        frontier=[{"url": "https://example.test/child", "depth": 1}],
        host_policy=UNRESTRICTED_HOST_POLICY,
        tier=deployment_tier(),
    )

    assert loaded.frontier == []
    assert loaded.in_flight == [FrontierEntry(canonical("https://example.test/child"), 1)]
    connection.close()


def test_read_row_normalizes_outside_the_store_lock():
    """``_read_row`` must not deserialize or normalize under ``self._lock``:
    ``row_to_state``/``normalize_job_state`` re-derive the whole job's identity per load, and holding the
    store lock across that work blocks every writer behind one reader's CPU work.
    """
    offenders = calls_inside_self_lock(
        "packages/core/src/crawlutron/storage/job_store.py",
        ("_read_row", "_row_to_job"),
        ("_row_to_job", "row_to_state"),
    )
    assert offenders == [], (
        "_read_row/_row_to_job deserializes/normalizes inside the store lock: "
        "one slow load blocks every writer behind a reader's CPU work"
    )


def test_checkpoint_truncates_the_wal_under_the_store_lock():
    """The checkpoint's lock discipline lives in the door, not at a peer call site."""
    offenders = calls_inside_self_lock(
        "packages/core/src/crawlutron/storage/job_store.py",
        ("checkpoint",),
        ("wal_checkpoint",),
    )
    assert len(offenders) == 1 and "wal_checkpoint() runs under self._lock" in offenders[0], (
        f"checkpoint must truncate the WAL under its own lock: {offenders}"
    )


def test_same_length_results_replacement_is_persisted(job_store):
    """Same-length replacement of results must be persisted, not skipped: the accumulator short-circuits on
    ``persisted == len(results)``, so with a same-length swap the old content survives unless the persist
    is keyed on content identity.
    """
    job = job_store.create("http://example.com/", CrawlPolicy())
    job.results = [{"url": "http://example.com/a", "status": "success"}]
    job_store.save(job)

    job = job_store.load(job.job_id)
    job.results = [{"url": "http://example.com/b", "status": "success"}]
    job_store.save(job)

    loaded = job_store.load(job.job_id)
    assert loaded is not None
    assert len(loaded.results) == 1
    assert loaded.results[0]["url"] == "http://example.com/b"


def test_same_length_visited_replacement_is_persisted(job_store):
    """Same-length replacement of the visited set must be persisted."""
    job = job_store.create("http://example.com/", CrawlPolicy())
    job.visited = OrderedUrlSet([canonical("http://example.com/a")])
    job_store.save(job)

    job = job_store.load(job.job_id)
    job.visited = OrderedUrlSet([canonical("http://example.com/b")])
    job_store.save(job)

    loaded = job_store.load(job.job_id)
    assert loaded is not None
    assert loaded.visited == OrderedUrlSet([canonical("http://example.com/b")])


def test_same_length_frontier_replacement_is_persisted(job_store):
    """Same-length frontier replacement persists: a reload leaves
    ``frontier_mark == len(frontier)``, so the swap hit the ``mark == len``
    short circuit and skipped the persist."""
    job = job_store.create("http://example.com/", CrawlPolicy())
    seed_frontier(job, frontier(["http://example.com/page2"]))
    job_store.save(job)

    job_id = job.job_id
    job = job_store.load(job_id)
    job.frontier = [FrontierEntry(url=canonical("http://example.com/page3"), depth=0)]
    job_store.save(job)

    loaded = job_store.load(job_id)
    assert loaded is not None
    assert loaded.frontier == [FrontierEntry(url=canonical("http://example.com/page3"), depth=0)]
