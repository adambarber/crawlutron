"""The frontier queue's saved identity is complete: no list mutation hides from it.

The persist's no-op fast path compares ``(len(queue), queue.version)``, so the
one thing this type must never do is change its content while both stay equal.
"""

from __future__ import annotations

from typing import cast

import pytest

from crawlutron.storage.job_store_collections import FrontierEntry, FrontierQueue
from tests._policy_factories import canonical


def _entry(name: str, depth: int = 1, priority: float = 0.0) -> FrontierEntry:
    return FrontierEntry(canonical(f"https://example.test/{name}"), depth, priority)


_A, _B, _C = _entry("a", priority=0.1), _entry("b", priority=0.2), _entry("c", priority=0.3)


_MUTATIONS = [
    pytest.param(lambda queue: queue.append(_C), id="append"),
    pytest.param(lambda queue: queue.extend([_C]), id="extend"),
    pytest.param(lambda queue: queue.insert(1, _C), id="insert"),
    pytest.param(lambda queue: queue.pop(), id="pop"),
    pytest.param(lambda queue: queue.remove(_A), id="remove"),
    pytest.param(lambda queue: queue.clear(), id="clear"),
    pytest.param(lambda queue: queue.__setitem__(0, _C), id="setitem-index"),
    pytest.param(lambda queue: queue.__setitem__(slice(0, 1), [_C]), id="setitem-slice"),
    pytest.param(lambda queue: queue.__delitem__(0), id="delitem-index"),
    pytest.param(lambda queue: queue.__delitem__(slice(0, 1)), id="delitem-slice"),
    pytest.param(lambda queue: queue.__iadd__([_C]), id="iadd"),
    pytest.param(lambda queue: queue.__imul__(2), id="imul"),
    pytest.param(lambda queue: queue.sort(key=lambda entry: -entry.priority), id="sort"),
    pytest.param(lambda queue: queue.reverse(), id="reverse"),
]


@pytest.mark.parametrize("mutate", _MUTATIONS)
def test_every_list_mutation_moves_the_saved_identity(mutate):
    queue = FrontierQueue([_A, _B])
    before = (len(queue), queue.version)

    mutate(queue)

    assert (len(queue), queue.version) != before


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
