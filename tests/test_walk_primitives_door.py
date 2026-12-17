"""The walk primitives live in ``scripts``; the test tree reaches them through one shim.

A double planted on the shim shadows only the shim, because the moved bodies
resolve their own module's globals -- so only the declaring module can be patched.
"""

from __future__ import annotations

import ast
import inspect
import pathlib
import sys

import pytest

import scripts.walk_primitives as door
import utils.paths as paths
from tests import _walk_primitives as shim

_MOVED = (
    "canonical_tree",
    "canonical_tree_from_source",
    "clear_discovery_cache",
    "discovered_files",
    "parsed_source",
    "read_file_text",
    "tree_paths_under",
    "trees_under",
)

_CALLABLES = tuple(name for name in _MOVED if callable(getattr(door, name)))

_DECLARED_SURFACE = (
    "ADMISSION_ROOT",
    "APP_ROOT",
    "APP_ROOTS",
    "COMMAND_TOKENS",
    "MCP_ROOT",
    "PACKAGE_ROOTS",
    "REPO_ROOT",
    "REST_ROOT",
    "SAFE_URL_ROOT",
    "SCAN_ROOTS",
    "TESTS_DIR",
    "TRANSPORT_DIR",
    "canonical_tree",
    "canonical_tree_from_source",
    "discovered_files",
    "get_test_roots",
    "import_roots",
    "is_exempt",
    "member_import_names",
    "member_src_roots",
    "package_roots",
    "path_components",
    "prepend_member_roots",
    "python_bearing_roots",
    "python_files_under",
    "reachable_command_texts",
    "read_file_text",
    "relative_posix",
    "root_module_files",
    "scan_findings",
    "scan_roots",
    "scanned_files",
    "tree_paths_under",
    "uv_workspace_members",
    "workspace_package_dirs",
    "workspace_project",
)

_PATH_DOOR_NAMES = (
    "REPO_ROOT",
    "SCAN_ROOTS",
    "get_test_roots",
    "import_roots",
    "package_roots",
    "scan_roots",
    "workspace_package_dirs",
)


@pytest.mark.parametrize("name", _MOVED)
def test_the_shim_hands_back_the_declaring_objects(name: str) -> None:
    """Identity rather than equality: a re-implemented shim would satisfy ``==`` and drift."""
    assert getattr(shim, name) is getattr(door, name)


@pytest.mark.parametrize("name", _CALLABLES)
def test_every_moved_callable_declares_the_scripts_home(name: str) -> None:
    """``__module__`` names where the body was written; a local copy in the shim would say here."""
    assert inspect.unwrap(getattr(shim, name)).__module__ == "scripts.walk_primitives"


def test_the_primary_bodies_resolve_the_door_globals() -> None:
    """A body's name lookups go through its defining module's dict, never an importer's."""
    assert door.discovered_files.__globals__ is vars(door)
    assert door.read_file_text.__globals__ is vars(door)
    assert door.trees_under.__globals__ is vars(door)


def test_the_shim_keeps_the_declared_surface_unchanged() -> None:
    """The same 34 names moved, so one door still answers every test-side call; the
    roster's order belongs to the tree-wide sorted-roster gate.
    """
    assert sorted(shim.__all__) == sorted(_DECLARED_SURFACE)


@pytest.mark.parametrize("name", _PATH_DOOR_NAMES)
def test_the_path_doors_stay_utils_paths_objects(name: str) -> None:
    """``utils.paths`` stays the single owner of layout truth; the shim only re-exports it."""
    assert getattr(shim, name) is getattr(paths, name)


def test_a_double_on_the_shim_cannot_bind_the_door(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RED half of the retarget: patching the shim leaves the real door body untouched."""
    target = tmp_path / "probe.txt"
    target.write_text("live text\n", encoding="utf-8")
    monkeypatch.setattr(shim, "read_file_text", lambda *args, **kwargs: "SHIM-DOUBLE")
    assert door.read_file_text is not shim.read_file_text
    assert door.read_file_text(target) == "live text\n"


def test_the_git_double_binds_only_on_the_declaring_module(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QUIET half: the door's ``run_git`` is the address a fallback test must patch, and
    the shim has no such name to patch -- a shim-side double would silently never bind."""
    assert not hasattr(shim, "run_git")
    tree = tmp_path / "tree"
    (tree / ".git").mkdir(parents=True)
    (tree / "alpha.py").write_text("x = 1\n", encoding="utf-8")
    calls: list[tuple[str, ...]] = []

    def recorder(*args: str, **kwargs: object) -> None:
        calls.append(args)

    monkeypatch.setattr(door, "run_git", recorder)
    assert shim.discovered_files(tree, "*.py") == (tree / "alpha.py",)
    assert calls and calls[0][0] == "ls-files"


def test_clearing_the_tree_cache_makes_a_new_module_visible(tmp_path: pathlib.Path) -> None:
    """The memo is keyed on the directory, so a caller that changes a walked tree must reset
    it to see the change -- a reset that misses the live cache leaves the stale walk standing."""
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "first.py").write_text("value = 1\n", encoding="utf-8")
    before = door.trees_under(tree)
    (tree / "second.py").write_text("value = 2\n", encoding="utf-8")
    assert door.trees_under(tree) == before, "the memo must answer the pre-add walk while warm"
    door.clear_tree_cache()
    names = {path.name for path, _tree in door.trees_under(tree)}
    assert names == {"first.py", "second.py"}, "the reset left the stale walk in place"


def test_the_door_imports_no_test_module() -> None:
    """The no-cycle guarantee: a ``tests`` import here would close the edge the move removes."""
    source = door.read_file_text(paths.REPO_ROOT / "scripts" / "walk_primitives.py")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    roots = {name.split(".")[0] for name in imported}
    assert "tests" not in roots, f"the door imports the test tree: {sorted(imported)}"
    project = {name for name in imported if name.split(".")[0] not in sys.stdlib_module_names}
    assert project == {"scripts.git_files"}, f"the door's project fan-out grew: {sorted(project)}"
