"""Probe helpers: a memoized walk's repeat call is served from the cache."""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Callable, Iterable, Sequence
from unittest import mock

import pytest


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
    """Call ``call()`` twice against a cold cache; the repeat must reuse the cached walk.

    Value equality pins determinism; the rglob spy pins that the repeat never walked."""
    original = pathlib.Path.rglob
    with mock.patch.object(pathlib.Path, "rglob", autospec=True, side_effect=original) as spy:
        first = call()
        walked_once = spy.call_count
        second = call()
    assert walked_once > 0, "the first measured call walked nothing; the derivation is not filesystem-derived"
    assert second == first, "a repeat call changed the result; the cached walk is not reused"
    extra_walks = spy.call_count - walked_once
    assert not extra_walks, f"a repeat call walked the tree {extra_walks} more times"
    return second


def spy_path_reads(monkeypatch: pytest.MonkeyPatch) -> list[pathlib.Path]:
    """Record every ``Path.read_text`` through the real disk door for this test."""
    reads: list[pathlib.Path] = []
    original = pathlib.Path.read_text

    def recording(self: pathlib.Path, *args, **kwargs) -> str:
        reads.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", recording)
    return reads


def assert_warm_tree_walk(
    label: str,
    cold: Sequence[tuple[pathlib.Path, ast.Module]],
    warm: Sequence[tuple[pathlib.Path, ast.Module]],
    reads: Sequence[pathlib.Path],
) -> None:
    """Assert a warm tree walk read nothing and returned the cold tree objects."""
    assert not reads, f"{label} re-read {len(reads)} file(s): {reads}"
    assert len(warm) == len(cold)
    assert all(warm_tree is cold_tree for (_, warm_tree), (_, cold_tree) in zip(warm, cold, strict=True))


def assert_rule_scope_reuses_warm_trees(
    label: str,
    surface: Iterable[pathlib.Path] | None,
    walk: Callable[[], Sequence[tuple[pathlib.Path, ast.Module]]],
    reads: list[pathlib.Path],
) -> None:
    """Assert a rule scope reads its declared surface once cold and nothing warm."""
    cold = walk()
    cold_paths = {path for path, _ in cold}
    assert cold_paths, f"{label} resolved no declared modules"
    assert cold_paths == set(surface or ())
    assert set(reads) == cold_paths and len(reads) == len(cold_paths), f"{label} cold read count drifted"
    reads.clear()
    warm = walk()
    assert_warm_tree_walk(label, cold, warm, reads)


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
