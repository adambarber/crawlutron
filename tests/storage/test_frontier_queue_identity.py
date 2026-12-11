"""The frontier queue's saved identity is complete: no list mutation hides from it.

The persist compares ``(len, version, order)``, so a content change must move one
of them -- and the one order-free door exists only for the runner's logged pops.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.service.job_frontier import pop_frontier
from crawlutron.storage.job_store import CrawlJobState
from crawlutron.storage.job_store_collections import FrontierEntry, FrontierQueue
from tests._job_store_doubles import loaded_job, seed_frontier
from tests._policy_factories import canonical
from tests._policy_factories import job_store as store_on


def _entry(name: str, depth: int = 1, priority: float = 0.0) -> FrontierEntry:
    return FrontierEntry(canonical(f"https://example.test/{name}"), depth, priority)


_A, _B, _C = _entry("a", priority=0.1), _entry("b", priority=0.2), _entry("c", priority=0.3)

_ROOT = "https://example.test/root"

#: Every callable ``list`` owns that is a pure read; a mutator added to ``list``
#: on a future Python is absent here, so the coverage pin fails until it is driven.
_PURE_LIST_NAMES = frozenset(
    {
        "__add__",
        "__class_getitem__",
        "__contains__",
        "__eq__",
        "__ge__",
        "__getattribute__",
        "__getitem__",
        "__gt__",
        "__hash__",
        "__iter__",
        "__le__",
        "__len__",
        "__lt__",
        "__mul__",
        "__ne__",
        "__new__",
        "__repr__",
        "__reversed__",
        "__rmul__",
        "__sizeof__",
        "copy",
        "count",
        "index",
    }
)


def _list_mutators() -> set[str]:
    """The names ``list`` itself exposes that are not reads: derived, not listed."""
    return {name for name, member in vars(list).items() if callable(member)} - _PURE_LIST_NAMES


#: Mutators that only append at the end: they cannot restore a length, so a
#: sequence hiding behind (len, version) must contain one of the bumping ops.
_GROWTH_ONLY = frozenset({"__iadd__"})

#: Growing at the tail disturbs nothing ahead of it, so ``order`` may stand still.
_TAIL_ONLY = frozenset({"append", "extend", "__iadd__"})


#: One driver per mutator, each paired with a partner that restores the length
#: where one exists (None where the mutation has no length to restore).
_DRIVERS = {
    "append": (lambda queue: queue.append(_C), lambda queue: queue.pop()),
    "extend": (lambda queue: queue.extend([_C]), lambda queue: queue.__delitem__(slice(-1, None))),
    "insert": (lambda queue: queue.insert(1, _C), lambda queue: queue.pop(1)),
    "pop": (lambda queue: queue.pop(0), lambda queue: queue.append(_C)),
    "remove": (lambda queue: queue.remove(_A), lambda queue: queue.append(_C)),
    "clear": (lambda queue: queue.clear(), lambda queue: queue.extend([_A, _B])),
    "reverse": (lambda queue: queue.reverse(), None),
    "sort": (lambda queue: queue.sort(key=lambda entry: entry.priority), None),
    "__init__": (lambda queue: queue.__init__([_C]), None),
    "__setitem__": (lambda queue: queue.__setitem__(0, _C), lambda queue: queue.__setitem__(0, _A)),
    "__delitem__": (lambda queue: queue.__delitem__(0), lambda queue: queue.insert(0, _A)),
    "__iadd__": (lambda queue: queue.__iadd__([_C]), lambda queue: queue.__delitem__(slice(-1, None))),
    "__imul__": (
        lambda queue: queue.__imul__(2),
        lambda queue: queue.__delitem__(slice(len(queue) // 2, None)),
    ),
}


def test_the_matrix_drives_every_list_mutator():
    assert set(_DRIVERS) == _list_mutators()


@pytest.mark.parametrize("name", sorted(_DRIVERS))
def test_every_list_mutator_moves_or_only_grows_the_saved_identity(name):
    """A mutator is never invisible to (len, version) -- a sequence restoring
    the length cannot restore the identity."""
    mutate, restore = _DRIVERS[name]
    queue = FrontierQueue([_A, _B])
    before = (len(queue), queue.version)
    before_order = queue.order

    mutate(queue)
    if name in _TAIL_ONLY:
        assert queue.order == before_order, f"{name} only grows the tail but moved order"
    else:
        assert queue.order != before_order, f"{name} disturbed the prefix but kept order"
    if name in _GROWTH_ONLY:
        # `+=` cannot be overridden honestly under the list stub (mypy rejects every
        # subclass signature); it only appends, so a length restore needs a bumping op.
        assert len(queue) > before[0], f"{name} is exempt from the bump but did not grow"
    else:
        assert queue.version != before[1], f"{name} alone left the saved identity untouched"
    if restore is not None:
        restore(queue)
        assert len(queue) == before[0], f"{name}'s partner did not restore the length"
        assert (len(queue), queue.version) != before


@pytest.fixture
def store(tmp_path):
    """One real JobStore on its own database, closed on exit."""
    live = store_on(tmp_path / "jobs.db")
    yield live
    live.close()


def _reloaded_after(store, mutate) -> list[FrontierEntry]:
    """A saved queue, a mutation sequence that restores its length, then the reload."""
    job = store.create(_ROOT, CrawlPolicy())
    seed_frontier(job, [_A, _B])
    store.save(job)
    loaded = loaded_job(store, job.job_id)
    store.save(loaded)  # the saved identity is this exact queue
    before = len(loaded.frontier)
    mutate(loaded.frontier)
    assert len(loaded.frontier) == before, "the sequence must restore the length to hide behind"
    store.save(loaded)
    return loaded_job(store, job.job_id).frontier


def test_a_pop_then_append_is_not_hidden_by_the_saved_identity(store):
    assert _reloaded_after(store, lambda queue: (queue.pop(0), queue.append(_C))) == [_B, _C]


def test_a_remove_then_append_is_not_hidden_by_the_saved_identity(store):
    assert _reloaded_after(store, lambda queue: (queue.remove(_A), queue.append(_C))) == [_B, _C]


def test_a_delitem_then_insert_is_not_hidden_by_the_saved_identity(store):
    assert _reloaded_after(store, lambda queue: (queue.__delitem__(0), queue.insert(1, _C))) == [_B, _C]


def test_a_delitem_then_appends_is_not_hidden_by_the_saved_identity(store):
    """Kills the mutant that reverts ``__delitem__`` to a version-only bump.

    The resync gate reads only the order stamp, and a delete followed by two
    appends leaves a stale persisted prefix behind the mark.
    """
    job = store.create(_ROOT, CrawlPolicy())
    seed_frontier(job, [_A, _B, _C])
    store.save(job)
    loaded = loaded_job(store, job.job_id)

    del loaded.frontier[0]
    loaded.frontier.append(_entry("x1"))
    loaded.frontier.append(_entry("x2"))
    live = list(loaded.frontier)

    store.save(loaded)

    assert loaded_job(store, job.job_id).frontier == live


def test_a_logged_pop_keeps_the_tail_delta_for_the_next_admitted_batch(store, monkeypatch):
    """Kills the mutant that makes the prefix-discard door bump order.

    The reload equality proves the kept tail is what persisted, not only that
    no resync was counted.
    """
    job = store.create(_ROOT, CrawlPolicy())
    seed_frontier(job, [_entry(f"p{i}") for i in range(10)])
    store.save(job)
    loaded = loaded_job(store, job.job_id)
    resyncs: list[str] = []
    monkeypatch.setattr(store._accumulators, "_frontier_resync", resyncs.append)

    pop_frontier(loaded)
    loaded.frontier.extend([_entry("x1"), _entry("x2")])
    live = list(loaded.frontier)
    store.save(loaded)

    assert resyncs == [], "a logged pop lost the tail delta and resynced the queue"
    assert loaded_job(store, job.job_id).frontier == live, "the kept tail is not what persisted"


def _first_save_digest_cost(tmp_path, count: int) -> int:
    writer = store_on(tmp_path / f"jobs{count}.db")
    job = writer.create(_ROOT, CrawlPolicy())
    seed_frontier(job, [_entry(f"p{i}") for i in range(count)])
    writer.save(job)
    reader = store_on(tmp_path / f"jobs{count}.db")
    try:
        loaded = loaded_job(reader, job.job_id)
        before = reader._accumulators.digest_work_bytes()
        reader.save(loaded)
        return reader._accumulators.digest_work_bytes() - before
    finally:
        reader.close()
        writer.close()


def test_a_loaded_queue_saves_without_digesting_it(tmp_path):
    """The load seeds the saved identity: a fresh process's first save is free."""
    small = _first_save_digest_cost(tmp_path, 2)
    large = _first_save_digest_cost(tmp_path, 200)

    assert large <= small + 50, f"the first save after a load digested the queue: {large} bytes vs {small}"


def test_two_fresh_queues_never_share_a_version():
    """A loaded queue must not collide with a baseline saved by an older one."""
    assert FrontierQueue().version != FrontierQueue([_A]).version


def test_assigning_an_equal_list_is_not_a_mutation():
    queue = FrontierQueue([_A, _B])
    before = queue.version

    queue.assign([_A, _B])

    assert queue.version == before


def test_assigning_a_different_list_is_a_mutation():
    queue = FrontierQueue([_A, _B])
    before = queue.version

    queue.assign([_A, _C])

    assert queue.version != before
    assert queue == [_A, _C]


def test_an_index_rejects_an_iterable():
    queue = FrontierQueue([_A])

    with pytest.raises(TypeError, match="one frontier entry"):
        queue[0] = cast("FrontierEntry", [_B])


def test_a_slice_rejects_a_single_entry():
    queue = FrontierQueue([_A])

    with pytest.raises(TypeError, match="iterable"):
        queue[0:1] = cast("list[FrontierEntry]", _B)


def test_sorting_without_a_key_has_no_order():
    queue = FrontierQueue([_A, _B])

    with pytest.raises(TypeError, match="no natural order"):
        queue.sort()


def test_the_logged_discard_is_the_one_order_free_deletion():
    """Kills the mutant that makes the logged discard bump order."""
    queue = FrontierQueue([_A, _B, _C])
    before = queue.order

    queue.discard_logged([_B], removed=[_B])

    assert queue == [_A, _C]
    assert queue.order == before
    assert queue.version != before


def test_the_logged_discard_removes_one_occurrence_per_named_entry():
    """Kills a set-based implementation: a repeated entry is removed once."""
    queue = FrontierQueue([_A, _A, _B])

    queue.discard_logged([_A], removed=[_A])

    assert queue == [_A, _B]


def test_the_logged_discard_cannot_run_without_naming_the_removed_batch():
    """The log is the contract: the batch is required, so nothing discards unlogged."""
    queue = FrontierQueue([_A, _B])
    discard: Callable[..., None] = queue.discard_logged  # widened: the missing batch is the subject

    with pytest.raises(TypeError, match="removed"):
        discard([_B])

    assert queue == [_A, _B]


def test_the_logged_discard_refuses_a_batch_the_log_does_not_name():
    queue = FrontierQueue([_A, _B])
    before = (queue.version, queue.order, list(queue))

    with pytest.raises(ValueError, match="disagree"):
        queue.discard_logged([_B], removed=[_A])

    assert (queue.version, queue.order, list(queue)) == before


def test_the_logged_discard_refuses_a_logged_entry_the_queue_cannot_supply():
    queue = FrontierQueue([_A])

    with pytest.raises(ValueError, match="not in the queue"):
        queue.discard_logged([_B], removed=[_B])

    assert queue == [_A]


def test_deleting_from_an_empty_queue_moves_nothing():
    """A refused delete is not a mutation: the identity it never changed stays."""
    queue = FrontierQueue()
    before = (queue.version, queue.order)

    with pytest.raises(IndexError):
        queue.__delitem__(0)

    assert (queue.version, queue.order) == before


def test_deleting_the_only_entry_empties_the_queue_and_moves_order():
    queue = FrontierQueue([_A])
    before = queue.order

    del queue[0]

    assert queue == []
    assert queue.order != before


def test_the_logged_discard_logs_the_removals_and_moves_the_mark():
    """The state door's three effects are one move: log, mark, order-free delete."""
    job = CrawlJobState(job_id="door", policy=CrawlPolicy())
    job.frontier = [_A, _B, _C]
    job.frontier_mark = 3
    queue = job.frontier
    assert isinstance(queue, FrontierQueue)
    before = queue.order

    job.discard_logged_frontier([_A], mark=2)

    assert queue == [_B, _C]
    assert job.frontier_removed == [_A.url]
    assert job.frontier_mark == 2
    assert queue.order == before


def test_the_logged_discard_still_works_on_an_untracked_list():
    """object.__setattr__ bypasses the queue door; the discard must not assume it."""
    job = CrawlJobState(job_id="untracked", policy=CrawlPolicy())
    object.__setattr__(job, "frontier", [_A, _B])

    job.discard_logged_frontier([_A], mark=1)

    assert job.frontier == [_B]
    assert job.frontier_mark == 1


def test_a_refused_logged_discard_logs_nothing_and_keeps_the_mark():
    """The log and the mark follow a removal that happened, never precede it."""
    job = CrawlJobState(job_id="refused", policy=CrawlPolicy())
    job.frontier = [_A, _B]
    job.frontier_mark = 2

    with pytest.raises(ValueError, match="not in the queue"):
        job.discard_logged_frontier([_C], mark=0)

    assert job.frontier_removed == []
    assert job.frontier_mark == 2
    assert job.frontier == [_A, _B]
