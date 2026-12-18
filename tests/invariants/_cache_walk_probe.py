"""Probe helpers: a memoized walk's repeat call is served from the cache."""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Callable
from unittest import mock


def assert_second_call_skips_the_walk(call: Callable[..., object], *args: object, root: ast.AST) -> object:
    """Walk ``call(*args)`` on ``root`` twice; the second call must not re-walk it.

    Returns the second result so the caller can pin determinism."""
    walked: list[ast.AST] = []
    real_walk = ast.walk

    def counting(node: ast.AST):
        walked.append(node)
        return real_walk(node)

    with mock.patch("ast.walk", counting):
        result = call(*args)
    assert root not in walked, "detector re-walked the tree; node cache not reused"
    return result


def assert_repeat_call_skips_the_walk[T](call: Callable[[], T]) -> T:
    """Call ``call()`` twice against a cold cache; the repeat must reuse the first result.

    Identity is the order-independent clause: a warmed cache still hands back one object."""
    original = pathlib.Path.rglob
    with mock.patch.object(pathlib.Path, "rglob", autospec=True, side_effect=original) as spy:
        first = call()
        walked_once = spy.call_count
        second = call()
    assert walked_once > 0, "the first measured call walked nothing; the derivation is not filesystem-derived"
    assert second is first, "a repeat call built a second object; the declaration carries no cache"
    extra_walks = spy.call_count - walked_once
    assert not extra_walks, f"a repeat call walked the tree {extra_walks} more times"
    return second


def assert_scan_leaves_no_walk_caches[T](scan: Callable[[], T]) -> T:
    """Run ``scan`` cold and prove no parse, node or derived walk cache retained state."""
    from crawlutron.runtime import process_state as runtime_state
    from scripts import walk_primitives as script_walk
    from tests import _walk_primitives as walk
    from tests import _walk_readers, _walk_resolution
    from tests.invariants import _registry_machinery

    runtime_state.reset_all_process_state()
    baseline = len(script_walk._PARSE_CACHE)
    result = scan()
    assert baseline == 0, f"the cold baseline kept {baseline} parse entries"
    assert len(script_walk._PARSE_CACHE) == baseline, (
        f"the streamed scan retained {len(script_walk._PARSE_CACHE)} parse entries"
    )
    assert not (walk._NODES_BY_ROOT or walk._PARENTS_BY_ROOT or walk._NODES_BY_KIND), (
        "the streamed scan retained node or parent caches"
    )
    warm = [
        name
        for name, cached in (
            ("subtree", _walk_readers.local_subtree),
            ("calls", _walk_readers.local_calls),
            ("bindings", _walk_resolution._import_bindings),
            ("definitions", _registry_machinery._tree_definitions),
        )
        if cached.cache_info().currsize
    ]
    assert not warm, f"the streamed scan retained per-tree caches: {warm}"
    return result
