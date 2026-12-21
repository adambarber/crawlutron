"""Subprocess collection contracts for the tests/invariants directory marker hook."""

from __future__ import annotations

from pathlib import Path

from tests._marker_scope_harness import assert_workspace_import, collect_nodes
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

_INVARIANTS_CONFTEST = REPO_ROOT / "tests" / "invariants" / "conftest.py"
_SCAN_TARGETS = ("tests/invariants", "tests/invariants_extra")


def _layout_with_invariants(tmp_path: Path) -> Path:
    """Write a conftest, nested invariants test and substring sibling tree."""
    tests_root = tmp_path / "tests"
    invariants = tests_root / "invariants"
    nested = invariants / "nested"
    sibling = tests_root / "invariants_extra"
    nested.mkdir(parents=True)
    sibling.mkdir(parents=True)
    (invariants / "conftest.py").write_text(read_file_text(_INVARIANTS_CONFTEST), encoding="utf-8")
    (invariants / "test_a.py").write_text(
        "def test_a_under_invariants() -> None:\n    assert True\n", encoding="utf-8"
    )
    (nested / "test_b.py").write_text(
        "def test_b_nested_under_invariants() -> None:\n    assert True\n", encoding="utf-8"
    )
    (sibling / "test_c.py").write_text(
        "def test_c_invariants_extra_sibling() -> None:\n    assert True\n", encoding="utf-8"
    )
    return tmp_path


def _marked_nodes(tmp_path: Path, marker: str) -> tuple[int, list[str], str]:
    root = _layout_with_invariants(tmp_path)
    returncode, nodes, output = collect_nodes(root, "-m", marker, *_SCAN_TARGETS)
    return returncode, nodes, output


def test_structural_marker_selects_exactly_invariants_nodes(tmp_path: Path) -> None:
    """-m structural selects both invariants nodes (nested included), never the sibling."""
    assert_workspace_import()
    returncode, nodes, output = _marked_nodes(tmp_path, "structural")
    assert returncode == 0, output
    assert sorted(nodes) == [
        "tests/invariants/nested/test_b.py::test_b_nested_under_invariants",
        "tests/invariants/test_a.py::test_a_under_invariants",
    ], output


def test_not_structural_selects_only_the_substring_sibling(tmp_path: Path) -> None:
    """-m 'not structural' selects only the sibling; kills session-wide marking."""
    assert_workspace_import()
    returncode, nodes, output = _marked_nodes(tmp_path, "not structural")
    assert returncode == 0, output
    assert nodes == ["tests/invariants_extra/test_c.py::test_c_invariants_extra_sibling"], output
