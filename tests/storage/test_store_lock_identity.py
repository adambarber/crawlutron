"""Every store family locks on its database's identity, not the path it spells.

One parameterization over the families: the property and its proof are the
same, so two copies of a proof are two proofs to keep true.
"""

from __future__ import annotations

import pathlib
import threading
from collections.abc import Callable

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.storage.coordination_counters import CoordinationCounters
from crawlutron.storage.job_store import JobStore
from crawlutron.storage.sqlite_store import process_lock, store_lock_key
from tests._policy_factories import job_store


def _assert_locked_writer(lock_key: str, write: Callable[[], object], message: str) -> None:
    """Hold ``lock_key`` and prove ``write`` excludes on the same process lock."""
    done = threading.Event()
    attempting = threading.Event()

    def run() -> None:
        attempting.set()
        write()
        done.set()

    with process_lock(lock_key):
        worker = threading.Thread(target=run)
        worker.start()
        assert attempting.wait(5), "the writer never started while the lock was held"
        assert not done.is_set(), message
    worker.join(timeout=5)
    assert done.is_set()


#: The real store classes, bound by name so the proof cannot drift onto a shape
#: the stores do not have.
_Store = JobStore | CoordinationCounters
_Family = Callable[[], tuple[_Store, Callable[[], object]]]


def _job_family() -> tuple[JobStore, Callable[[], object]]:
    store = job_store(":memory:")
    return store, lambda: store.create("http://example.com/", CrawlPolicy())


def _counter_family() -> tuple[CoordinationCounters, Callable[[], object]]:
    store = CoordinationCounters(":memory:")
    return store, lambda: store.add("requests", 1.0)


_FAMILIES = pytest.mark.parametrize(
    "family",
    [_job_family, _counter_family],
    ids=["job-store", "coordination-store"],
)


@_FAMILIES
def test_two_inmemory_stores_take_distinct_locks(family: _Family) -> None:
    """Two unrelated in-memory stores must not serialize on one lock (#255):
    each store has its own private shared-cache database, so each locks on its
    own identity rather than the one path they all spell alike.
    """
    store_a, _ = family()
    store_b, _ = family()
    assert store_a.lock_key != store_b.lock_key


@_FAMILIES
def test_inmemory_store_locks_on_its_identity_not_the_shared_path(family: _Family) -> None:
    """The lock key names the store's own memory identity (#255): the path key
    every in-memory store spells alike would have put them all on one lock.
    """
    store, _ = family()
    assert store.lock_key.startswith("memory:")
    assert store.lock_key != store_lock_key(store.db_path)


@_FAMILIES
def test_a_store_write_waits_for_the_lock_it_names(family: _Family) -> None:
    """The store writes under the lock it names (#255): holding that lock holds
    the write, so the store and the migration that took the same key exclude
    each other.
    """
    store, write = family()
    _assert_locked_writer(store.lock_key, write, "the write finished although another holder owns the lock")


def test_migration_lock_keeps_one_identity_and_excludes_a_store(tmp_path: pathlib.Path) -> None:
    """A migration lock is the same object as the live store lock and excludes writes."""
    from crawlutron.storage import sqlite_store

    db = tmp_path / "shared.db"
    first = job_store(db)
    second = job_store(db)
    shared = first._lock
    key = first.lock_key
    try:
        assert second._lock is shared
        migration_lock = process_lock(key)
        assert migration_lock is shared
        assert migration_lock is second._lock
        _assert_locked_writer(
            key,
            lambda: second.create("http://example.com/", CrawlPolicy()),
            "the write finished although the migration lock was held",
        )
    finally:
        first.close()
        first.close()
        second.close()
    assert key not in vars(sqlite_store)["_PROCESS_LOCKS"]


def test_double_close_of_a_neighbour_never_evicts_a_live_store_lock(tmp_path: pathlib.Path) -> None:
    """A repeated close is idempotent: the live neighbour and migration share one lock."""
    from crawlutron.storage import sqlite_store

    db = tmp_path / "neighbour.db"
    first = job_store(db)
    second = job_store(db)
    shared = first._lock
    key = first.lock_key
    try:
        first.close()
        first.close()
        migration_lock = process_lock(key)
        assert migration_lock is shared, "double close evicted the shared lock identity"
        assert migration_lock is second._lock
        _assert_locked_writer(
            key,
            lambda: second.create("http://example.com/", CrawlPolicy()),
            "the live neighbour stopped excluding after a double close",
        )
    finally:
        second.close()
    assert key not in vars(sqlite_store)["_PROCESS_LOCKS"]


def test_last_token_release_never_orphans_a_handed_out_lock(tmp_path: pathlib.Path) -> None:
    """A tokenless caller already holding the entry keeps the same lock after close."""
    db = tmp_path / "raced.db"
    store = job_store(db)
    key = store.lock_key
    handed_out = process_lock(key)
    store.close()
    again = process_lock(key)
    assert again is handed_out, "the last token release orphaned a handed-out lock identity"

    def write_then_release() -> None:
        lock = process_lock(key)
        assert lock.acquire()
        lock.release()

    _assert_locked_writer(
        key,
        write_then_release,
        "a handed-out lock no longer excludes after the last token release",
    )


def test_a_tokenless_lock_context_prunes_its_key_when_released(tmp_path: pathlib.Path) -> None:
    """A migration-style lock context adds no lingering per-path entry after release."""
    from crawlutron.storage import sqlite_store

    key = store_lock_key(tmp_path / "migration.db")
    with process_lock(key):
        assert key in vars(sqlite_store)["_PROCESS_LOCKS"]
    assert key not in vars(sqlite_store)["_PROCESS_LOCKS"]
