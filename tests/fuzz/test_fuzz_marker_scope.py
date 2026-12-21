"""Subprocess collection contracts for the tests/fuzz directory marker hook."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from tests._walk_primitives import member_src_roots, read_file_text
from tests.chokepoint_paths import REPO_ROOT

_FUZZ_ROOT = REPO_ROOT / "tests" / "fuzz"
_FUZZ_REL = "tests/fuzz/"
_SIBLING_REL = "tests/invariants/test_result_shape.py"
_FUZZ_SELECTED = 55
_SIBLING_SELECTED = 10
_UNFILTERED_TOTAL = 65


def _workspace_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    roots = [str(path) for path in member_src_roots(REPO_ROOT)]
    env["PYTHONPATH"] = os.pathsep.join([*roots, str(REPO_ROOT)])
    return env


def _assert_workspace_import() -> None:
    import crawlutron

    module_path = Path(str(crawlutron.__file__)).resolve()
    assert module_path.is_relative_to(REPO_ROOT), module_path


def _run_pytest(cwd: Path, *args: str) -> tuple[int, str]:
    command = [
        sys.executable,
        "-m",
        "pytest",
        "--collect-only",
        "-q",
        "-o",
        "addopts=",
        "-p",
        "no:cacheprovider",
        *args,
    ]
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=_workspace_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode, completed.stdout + completed.stderr


def _collect(*args: str) -> tuple[int, list[str], str]:
    returncode, output = _run_pytest(REPO_ROOT, *args)
    nodes = [line for line in output.splitlines() if "::" in line and line.startswith("tests/")]
    return returncode, nodes, output


def _nested_scope_selection(tmp_path: Path) -> tuple[int, list[str], str]:
    fuzz_root = tmp_path / "fuzz"
    nested = fuzz_root / "nested"
    nested.mkdir(parents=True)
    (fuzz_root / "conftest.py").write_text(read_file_text(_FUZZ_ROOT / "conftest.py"), encoding="utf-8")
    (nested / "test_nested_fuzz.py").write_text(
        "def test_nested_fuzz_is_marked() -> None:\n    assert True\n", encoding="utf-8"
    )
    returncode, output = _run_pytest(tmp_path, "-m", "fuzz", str(fuzz_root))
    nodes = [line for line in output.splitlines() if "test_nested_fuzz" in line and "::" in line]
    return returncode, nodes, output


def test_fuzz_marker_selects_only_fuzz_directory_nodes(tmp_path: Path) -> None:
    """Row A: -m fuzz selects 55 fuzz nodes and no sibling; kills M1, M2 and M3."""
    _assert_workspace_import()
    returncode, nodes, output = _collect("-m", "fuzz", "tests/fuzz", "tests/invariants/test_result_shape.py")
    assert returncode == 0, output
    assert len(nodes) == _FUZZ_SELECTED, output
    assert all(node.startswith(_FUZZ_REL) for node in nodes), [
        node for node in nodes if not node.startswith(_FUZZ_REL)
    ]
    assert not any(node.startswith(_SIBLING_REL + "::") for node in nodes)
    nested_code, nested_nodes, nested_output = _nested_scope_selection(tmp_path)
    assert nested_code == 0, nested_output
    assert len(nested_nodes) == 1, nested_output


def test_not_fuzz_selects_zero_fuzz_and_every_sibling_node() -> None:
    """Row B: -m not fuzz leaves fuzz empty and selects all sibling nodes; kills M1, M3 and M4."""
    _assert_workspace_import()
    fuzz_code, fuzz_nodes, fuzz_output = _collect("-m", "not fuzz", "tests/fuzz")
    assert fuzz_code == 5, fuzz_output
    assert fuzz_nodes == []
    assert "no tests collected" in fuzz_output
    sibling_code, sibling_nodes, sibling_output = _collect(
        "-m", "not fuzz", "tests/invariants/test_result_shape.py"
    )
    assert sibling_code == 0, sibling_output
    assert len(sibling_nodes) == _SIBLING_SELECTED, sibling_output
    assert all(node.startswith(_SIBLING_REL + "::") for node in sibling_nodes)


def test_unfiltered_collection_counts_both_paths() -> None:
    """Row C: unfiltered collection returns 65 nodes total; kills M4 (hook drops items)."""
    _assert_workspace_import()
    returncode, nodes, output = _collect("tests/fuzz", "tests/invariants/test_result_shape.py")
    assert returncode == 0, output
    assert len(nodes) == _UNFILTERED_TOTAL, output
    assert sum(node.startswith(_FUZZ_REL) for node in nodes) == _FUZZ_SELECTED
    assert sum(node.startswith(_SIBLING_REL + "::") for node in nodes) == _SIBLING_SELECTED
