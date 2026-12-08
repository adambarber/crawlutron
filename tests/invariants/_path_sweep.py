"""The shared sweep over python-bearing roots: one walk, one scope policy."""

from __future__ import annotations

import ast
import pathlib

from tests._walk_primitives import SCAN_ROOTS, member_src_roots
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import canonical_tree, discovered_files, trees_under

_PATH_OWNER = "utils/paths.py"
_PATH_DOORS = frozenset({"tests/chokepoint_paths.py", "tests/_walk_primitives.py", _PATH_OWNER})

#: Production modules locating their own sibling data are not restating the repo layout.
_PRODUCTION_SRC = tuple(r.relative_to(REPO_ROOT).as_posix() for r in member_src_roots())


def sweep(detector, *, infrastructure_only: bool = False, door_test=None, tracked: bool = False) -> list[str]:
    """One detector over every python-bearing root, owner and door excluded.

    ``door_test`` swaps the owner-only skip for a wider door set; infrastructure_only
    drops production src; ``tracked`` enumerates git-tracked modules, not strays.
    """
    skip = door_test or (lambda relative: relative in _PATH_DOORS)
    out: list[str] = []
    for root in SCAN_ROOTS:
        trees = tracked_trees(REPO_ROOT / root) if tracked else trees_under(REPO_ROOT / root)
        for path, tree in trees:
            relative = path.relative_to(REPO_ROOT).as_posix()
            if skip(relative):
                continue
            if infrastructure_only and relative.startswith(_PRODUCTION_SRC):
                continue
            out.extend(detector(tree, path))
    return out


def tracked_trees(directory: pathlib.Path) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """``(path, tree)`` for the git-tracked modules under one root: strays are not shipped."""
    return tuple(
        (path, canonical_tree(path))
        for path in discovered_files(REPO_ROOT, "*.py")
        if path.is_relative_to(directory)
    )
