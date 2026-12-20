"""Residual walk-cache contracts: immutable discovery, retained-size cost, bounded ASTs."""

from __future__ import annotations

import ast
import gc
import pathlib
import sys
import weakref
from collections.abc import Mapping
from typing import cast

import pytest

import scripts.walk_primitives as door
from tests import _walk_primitives as shim
from tests.invariants._cache_walk_probe import assert_warm_tree_walk, spy_path_reads


def test_discovery_content_is_immutable_on_cold_and_warm_calls(tmp_path: pathlib.Path) -> None:
    """Kills M1 and M1b: cold and warm content mappings refuse item writes and deletes."""
    door.clear_discovery_cache()
    try:
        root = tmp_path / "tree"
        root.mkdir()
        doc = root / "alpha.md"
        doc.write_text("alpha\n", encoding="utf-8")
        cold = door.discovered_files(root, "*.md", include_content=True)
        assert isinstance(cold, Mapping) and not isinstance(cold, dict)
        cold_mutable = cast(dict[pathlib.Path, str], cold)
        with pytest.raises(TypeError):
            cold_mutable[doc] = "poisoned"
        with pytest.raises(TypeError):
            del cold_mutable[doc]
        assert cold[doc] == "alpha\n"
        warm = door.discovered_files(root, "*.md", include_content=True)
        assert warm is cold and warm[doc] == "alpha\n"
        assert isinstance(warm, Mapping) and not isinstance(warm, dict)
        warm_mutable = cast(dict[pathlib.Path, str], warm)
        with pytest.raises(TypeError):
            warm_mutable[doc] = "poisoned"
        assert door.discovered_files(root, "*.md", include_content=True)[doc] == "alpha\n"
    finally:
        door.clear_discovery_cache()


@pytest.mark.parametrize(
    ("text", "expected_storage"),
    (
        ("ok", 43),
        ("éé", 59),
        ("😀", 64),
        ("\ufffd\ufffdok", 66),
    ),
)
def test_discovery_cache_charges_retained_python_string_size(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, text: str, expected_storage: int
) -> None:
    """Kills M2a (UTF-8 bytes) and M2b (char length): exact retained storage at the cap."""
    assert sys.getsizeof(text) == expected_storage
    monkeypatch.setattr(door, "DISCOVERY_CACHE_MAX_CONTENT_BYTES", expected_storage)
    door.clear_discovery_cache()
    try:
        root = tmp_path / "encoded"
        root.mkdir()
        (root / "doc.md").write_text(text, encoding="utf-8")
        content = door.discovered_files(root, "*.md", include_content=True)
        assert content == {root / "doc.md": text}
        assert len(door._DISCOVERY_CACHE) == 1
        assert door._DISCOVERY_CACHE_BYTES == expected_storage
    finally:
        door.clear_discovery_cache()


def test_discovery_retained_bound_crosses_exact_fit_from_both_sides(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills M2a and M2b at both sides: exact retained size caches, one byte less does not."""
    text = "éé"
    size = sys.getsizeof(text)
    assert size == 59
    root = tmp_path / "boundary"
    root.mkdir()
    doc = root / "doc.md"
    doc.write_text(text, encoding="utf-8")
    door.clear_discovery_cache()
    try:
        monkeypatch.setattr(door, "DISCOVERY_CACHE_MAX_CONTENT_BYTES", size)
        fit = door.discovered_files(root, "*.md", include_content=True)
        assert fit == {doc: text}
        assert door._DISCOVERY_CACHE_BYTES == size and len(door._DISCOVERY_CACHE) == 1
        door.clear_discovery_cache()
        monkeypatch.setattr(door, "DISCOVERY_CACHE_MAX_CONTENT_BYTES", size - 1)
        over = door.discovered_files(root, "*.md", include_content=True)
        assert over == {doc: text}
        assert isinstance(over, Mapping) and not isinstance(over, dict)
        over_mutable = cast(dict[pathlib.Path, str], over)
        with pytest.raises(TypeError):
            over_mutable[doc] = "poisoned"
        assert door._DISCOVERY_CACHE_BYTES == 0 and len(door._DISCOVERY_CACHE) == 0
        doc.write_text("changed", encoding="utf-8")
        assert door.discovered_files(root, "*.md", include_content=True) == {doc: "changed"}
    finally:
        door.clear_discovery_cache()


def test_discovery_retained_cost_scales_linearly_with_double_n_content(
    tmp_path: pathlib.Path,
) -> None:
    """Kills M2a and M2b scaling: doubled ASCII content adds exactly one byte per character."""
    costs: list[int] = []
    for label, length in (("one", 12), ("two", 24)):
        root = tmp_path / label
        root.mkdir()
        text = "a" * length
        (root / "doc.md").write_text(text, encoding="utf-8")
        door.clear_discovery_cache()
        try:
            door.discovered_files(root, "*.md", include_content=True)
            costs.append(door._DISCOVERY_CACHE_BYTES)
        finally:
            door.clear_discovery_cache()
    assert costs == [sys.getsizeof("a" * 12), sys.getsizeof("a" * 24)]
    assert costs[0] == 53 and costs[1] == 65
    assert costs[1] - 41 == 2 * (costs[0] - 41)


def test_discovery_content_cost_reads_each_file_once_and_sums_retained_sizes(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills per-file encode cost and repeat reads: one read per file, exact summed storage."""
    texts = ("ok", "éé", "😀")
    root = tmp_path / "sources"
    root.mkdir()
    expected: dict[pathlib.Path, str] = {}
    for index, text in enumerate(texts):
        path = root / f"mod{index}.md"
        path.write_text(text, encoding="utf-8")
        expected[path] = text
    reads: list[pathlib.Path] = []
    original_read = door.read_file_text

    def recording_read(path: pathlib.Path, *, errors: str = "strict") -> str:
        reads.append(path)
        return original_read(path, errors=errors)

    monkeypatch.setattr(door, "read_file_text", recording_read)
    door.clear_discovery_cache()
    try:
        content = door.discovered_files(root, "*.md", include_content=True)
        assert dict(content) == expected
        assert len(reads) == len(texts)
        assert door._DISCOVERY_CACHE_BYTES == sum(sys.getsizeof(text) for text in texts)
        door.discovered_files(root, "*.md", include_content=True)
        assert len(reads) == len(texts), "a warm content hit re-read the files"
    finally:
        door.clear_discovery_cache()


def test_combined_ast_retention_cap_holds_across_directories(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills M3a, M3b and M3c: parse bound caps alive ASTs across dirs; path memo holds Paths."""
    declared = door.PARSE_CACHE_MAX_ENTRIES
    assert declared == 1536, f"parse ceiling pin moved: {declared}"
    bound = 4
    monkeypatch.setattr(door, "PARSE_CACHE_MAX_ENTRIES", bound)
    door.clear_tree_cache()
    try:
        directories: list[pathlib.Path] = []
        expected_paths: list[pathlib.Path] = []
        for directory_index in range(3):
            directory = tmp_path / f"dir{directory_index}"
            directory.mkdir()
            for module_index in range(3):
                path = directory / f"mod{module_index}.py"
                path.write_text(f"value = {directory_index * 3 + module_index}\n", encoding="utf-8")
                expected_paths.append(path)
            directories.append(directory)
        refs: list[weakref.ref[ast.AST]] = []

        def record(directory: pathlib.Path) -> None:
            for _path, tree in door.trees_under(directory):
                refs.append(weakref.ref(tree))

        for directory in directories:
            record(directory)
        gc.collect()
        alive = sum(1 for ref in refs if ref() is not None)
        assert len(refs) == len(expected_paths) == 9
        assert alive == bound, f"alive ASTs {alive} must equal the parse ceiling {bound}"
        assert door._tree_paths_under.cache_info().currsize == len(directories)
        cached_items = [item for directory in directories for item in door._tree_paths_under(directory)]
        assert set(cached_items) == set(expected_paths)
        assert all(isinstance(item, pathlib.Path) for item in cached_items)
        door._PARSE_CACHE.clear()
        gc.collect()
        assert sum(1 for ref in refs if ref() is not None) == 0, "path memo retained an AST"
        assert door._tree_paths_under.cache_info().currsize == len(directories)
        resolved = door.trees_under(directories[0])
        assert [path for path, _tree in resolved] == [
            path for path in expected_paths if path.parent == directories[0]
        ]
    finally:
        door.clear_tree_cache()


def _seed_discovery(tmp_path: pathlib.Path) -> None:
    """Populate one discovery content entry in a fresh searchable tree."""
    root = tmp_path / "tree"
    root.mkdir()
    (root / "doc.md").write_text("abc", encoding="utf-8")
    door.discovered_files(root, "*.md", include_content=True)


def test_result_owner_probe_reports_discovery_while_walk_probe_stays_blind(
    tmp_path: pathlib.Path,
) -> None:
    """Kills M4b and M4d: the result owner probes discovery; the walk probe ignores it."""
    from crawlutron.runtime import process_state
    from tests._walk_primitives import _RESULT_CACHE_OWNER

    process_state.reset_all_process_state()
    door.clear_discovery_cache()
    try:
        _seed_discovery(tmp_path)
        assert len(door._DISCOVERY_CACHE) == 1
        assert (shim._has_walk_cache_state(), shim._has_suite_result_cache_state()) == (False, True)
        assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is True
    finally:
        door.clear_discovery_cache()


def test_full_reset_clears_discovery_while_scoped_reset_spares_it(
    tmp_path: pathlib.Path,
) -> None:
    """Kills M4a and M4c: full reset clears discovery, the scoped sweep spares it."""
    from crawlutron.runtime import process_state

    process_state.reset_all_process_state()
    door.clear_discovery_cache()
    try:
        _seed_discovery(tmp_path)
        process_state.reset_all_process_state(per_test_only=True)
        assert len(door._DISCOVERY_CACHE) == 1, "the scoped sweep cleared discovery state"
        process_state.reset_all_process_state()
        assert len(door._DISCOVERY_CACHE) == 0, "the full reset left discovery state behind"
        assert door._DISCOVERY_CACHE_BYTES == 0
    finally:
        door.clear_discovery_cache()


def test_warm_trees_under_reuses_identical_trees_without_rereading(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills removing warm weak-index reuse: a repeat call reads no file and reuses ASTs."""
    tree = tmp_path / "warm"
    tree.mkdir()
    paths = []
    for index in range(2):
        path = tree / f"mod{index}.py"
        path.write_text(f"value = {index}\n", encoding="utf-8")
        paths.append(path)
    reads = spy_path_reads(monkeypatch)
    door.clear_tree_cache()
    try:
        cold = door.trees_under(tree)
        assert sorted(reads) == sorted(paths), "the read spy missed the cold walk"
        reads.clear()
        warm = door.trees_under(tree)
        assert_warm_tree_walk("warm trees_under", cold, warm, reads)
        assert [path for path, _ in warm] == [path for path, _ in cold]
    finally:
        door.clear_tree_cache()


def test_warm_trees_under_promotes_parse_entries_ahead_of_eviction(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills removing warm LRU promotion: the last walked paths survive the next insert."""
    bound = 2
    monkeypatch.setattr(door, "PARSE_CACHE_MAX_ENTRIES", bound)
    directory = tmp_path / "lru"
    directory.mkdir()
    first = directory / "first.py"
    second = directory / "second.py"
    first.write_text("value = 1\n", encoding="utf-8")
    second.write_text("value = 2\n", encoding="utf-8")
    other = tmp_path / "other.py"
    other.write_text("value = 3\n", encoding="utf-8")
    door.clear_tree_cache()
    try:
        cold = door.trees_under(directory)
        first_ref = weakref.ref(cold[0][1])
        second_ref = weakref.ref(cold[1][1])
        door.canonical_tree(first)
        warm = door.trees_under(directory)
        assert warm[0][1] is cold[0][1] and warm[1][1] is cold[1][1]
        del cold, warm
        door.canonical_tree(other)
        gc.collect()
        assert first_ref() is None, "the promoted first tree stayed after the next insert"
        assert second_ref() is not None, "the warm call left the second tree unpromoted"
    finally:
        door.clear_tree_cache()


def test_clear_tree_cache_drops_the_live_weak_index(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills omitting the weak-index clear: a held tree is not served after reset."""
    tree = tmp_path / "reset"
    tree.mkdir()
    module = tree / "mod.py"
    module.write_text("value = 1\n", encoding="utf-8")
    from crawlutron.runtime import process_state

    process_state.reset_all_process_state()
    door.clear_tree_cache()
    reads = spy_path_reads(monkeypatch)
    try:
        held = door.trees_under(tree)[0][1]
        assert reads == [module], "the read spy missed the cold walk"
        reads.clear()
        door.clear_tree_cache()
        module.write_text("value = 2\n", encoding="utf-8")
        refreshed = door.trees_under(tree)
        assert reads == [module], f"the reset served a cached tree without re-reading: {reads}"
        assert refreshed[0][1] is not held, "clear_tree_cache returned the pre-reset AST"
        assert _assigned_value(refreshed[0][1]) == 2
    finally:
        door.clear_tree_cache()


def test_app_trees_reuses_warm_trees_for_new_exclude_sets(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills per-exclude canonical_tree reloads: a new exclude set reads no warm app file."""
    import tests._walk_trees as walk_trees
    from crawlutron.runtime import process_state

    root = tmp_path / "member"
    root.mkdir()
    first = root / "first.py"
    second = root / "second.py"
    first.write_text("value = 1\n", encoding="utf-8")
    second.write_text("value = 2\n", encoding="utf-8")
    monkeypatch.setattr(walk_trees, "APP_ROOTS", (root,))
    process_state.reset_all_process_state()
    reads = spy_path_reads(monkeypatch)
    try:
        cold_paths = walk_trees.app_python_files()
        cold = walk_trees.app_trees()
        assert sorted(reads) == sorted([first, second]), "the read spy missed the cold walk"
        assert {path for path, _ in cold} == set(cold_paths)
        reads.clear()
        warm = walk_trees.app_trees(exclude=frozenset({"second.py"}))
        assert not reads, f"a new exclude set re-read {len(reads)} file(s): {reads}"
        assert {path for path, _ in warm} == set(
            walk_trees.app_python_files(exclude=frozenset({"second.py"}))
        )
        assert [path for path, _ in warm] == [first]
        assert warm[0][1] is cold[0][1]
    finally:
        process_state.reset_all_process_state()


def test_suite_trees_reuses_warm_test_trees_without_rereading(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills restoring canonical_tree per path: suite_trees reuses a warm test tree."""
    import tests.invariants._clock_family as clock_family
    from crawlutron.runtime import process_state

    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    module = tests_dir / "mod.py"
    module.write_text("value = 1\n", encoding="utf-8")
    cache_dir = tests_dir / "__pycache__"
    cache_dir.mkdir()
    ghost = cache_dir / "ghost.py"
    ghost.write_text("GHOST = 1\n", encoding="utf-8")
    monkeypatch.setattr(clock_family, "REPO_ROOT", tmp_path)
    process_state.reset_all_process_state()
    door.clear_tree_cache()
    reads = spy_path_reads(monkeypatch)
    try:
        warm = dict(door.trees_under(tests_dir))
        assert sorted(reads) == sorted([module, ghost]), "the read spy missed the cold test-tree read"
        reads.clear()
        trees = clock_family.suite_trees()
        assert not reads, f"suite_trees re-read {len(reads)} warm file(s): {reads}"
        assert {path for path, _ in trees} == set(clock_family.suite_paths())
        assert ghost not in {path for path, _ in trees}
        assert trees[0][1] is warm[module]
    finally:
        process_state.reset_all_process_state()
        door.clear_tree_cache()


def test_trees_under_serves_stale_content_until_clear_then_reads_fresh(
    tmp_path: pathlib.Path,
) -> None:
    """Kills early refresh or stale reset: content is stale until clear, then fresh bytes."""
    tree = tmp_path / "content"
    tree.mkdir()
    module = tree / "mod.py"
    module.write_text("BODY = 1\n", encoding="utf-8")
    door.clear_tree_cache()
    try:
        first = door.trees_under(tree)
        assert _assigned_value(first[0][1]) == 1
        module.write_text("BODY = 2\n", encoding="utf-8")
        stale = door.trees_under(tree)
        assert stale[0][1] is first[0][1]
        assert _assigned_value(stale[0][1]) == 1
        door.clear_tree_cache()
        fresh = door.trees_under(tree)
        assert fresh[0][1] is not first[0][1]
        assert _assigned_value(fresh[0][1]) == 2
    finally:
        door.clear_tree_cache()


def test_trees_under_serves_deleted_path_until_clear_then_drops_it(
    tmp_path: pathlib.Path,
) -> None:
    """Kills deletion drift: a deleted module stays in the warm walk until reset."""
    tree = tmp_path / "deleted"
    tree.mkdir()
    module = tree / "mod.py"
    module.write_text("BODY = 1\n", encoding="utf-8")
    door.clear_tree_cache()
    try:
        before = door.trees_under(tree)
        assert [path for path, _ in before] == [module]
        module.unlink()
        warm = door.trees_under(tree)
        assert [path for path, _ in warm] == [module]
        assert warm[0][1] is before[0][1]
        door.clear_tree_cache()
        after = door.trees_under(tree)
        assert after == ()
    finally:
        door.clear_tree_cache()


def test_warm_trees_under_reinserts_live_tree_within_public_bound(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills dropping live-tree re-registration: canonical_tree agrees within the public bound."""
    monkeypatch.setattr(door, "PARSE_CACHE_MAX_ENTRIES", 1)
    directory = tmp_path / "bound"
    directory.mkdir()
    first = directory / "first.py"
    first.write_text("value = 1\n", encoding="utf-8")
    other = tmp_path / "other.py"
    other.write_text("value = 2\n", encoding="utf-8")
    door.clear_tree_cache()
    try:
        held = door.trees_under(directory)[0][1]
        other_ref = weakref.ref(door.canonical_tree(other))
        warm = door.trees_under(directory)
        assert warm[0][1] is held
        assert door.canonical_tree(first) is held
        del warm
        gc.collect()
        assert other_ref() is None, "the warm reinsert exceeded the public parse bound"
    finally:
        door.clear_tree_cache()


def test_walk_probe_sees_live_weak_tree_with_empty_parse_cache(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills the walk probe ignoring the weak index: a held tree under bound 0 is visible."""
    from crawlutron.runtime import process_state

    monkeypatch.setattr(door, "PARSE_CACHE_MAX_ENTRIES", 0)
    process_state.reset_all_process_state()
    directory = tmp_path / "probe"
    directory.mkdir()
    (directory / "mod.py").write_text("value = 1\n", encoding="utf-8")
    try:
        held = door.trees_under(directory)
        assert len(held) == 1
        assert shim._has_walk_cache_state() is True, "the walk probe is blind to the live-tree index"
    finally:
        door.clear_tree_cache()


def _assigned_value(tree: ast.Module) -> object:
    """The constant assigned by the first top-level assignment in ``tree``."""
    assignment = next(node for node in tree.body if isinstance(node, ast.Assign))
    value = assignment.value
    assert isinstance(value, ast.Constant)
    return value.value
