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
