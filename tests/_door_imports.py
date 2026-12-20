"""Shared import-door offender builders for the invariant door rules."""

from __future__ import annotations

import ast
import pathlib

from tests.chokepoint_paths import REPO_ROOT, relative_posix
from tests.chokepoint_walks import from_imports, tree_paths_under, trees_under

TESTS_DIR = REPO_ROOT / "tests"
TESTS_DIR_PATHS = tree_paths_under(TESTS_DIR)
TESTS_PROOF_PATH = REPO_ROOT / "tests" / "_synthetic.py"


def door_tree_scope(*, exclude: frozenset[str]):
    """Every tree under tests/, minus the declared basename excludes."""
    return trees_under(TESTS_DIR)


def home_import_offenders(
    tree: ast.Module, path: pathlib.Path, *, homes: frozenset[str], door: str
) -> list[str]:
    """Imports off any implementation ``homes`` module must name ``door`` instead."""
    out: list[str] = []
    for node in from_imports(tree):
        if node.module not in homes:
            continue
        names = ", ".join(alias.name for alias in node.names)
        out.append(
            f"{relative_posix(path)}:{node.lineno}: {names} must import from {door}, not {node.module}"
        )
    return out


def governed_import_offenders(
    tree: ast.Module,
    path: pathlib.Path,
    *,
    door: str,
    governed: frozenset[str],
    mention_module: bool = True,
) -> list[str]:
    """Governed names imported off any module other than ``door``."""
    out: list[str] = []
    for node in from_imports(tree):
        if not node.module or node.module == door:
            continue
        for alias in node.names:
            if alias.name not in governed:
                continue
            source = f", not {node.module}" if mention_module else ""
            out.append(f"{relative_posix(path)}:{node.lineno}: {alias.name} must import from {door}{source}")
    return out


def surface_import_offenders(
    tree: ast.Module,
    path: pathlib.Path,
    *,
    door: str,
    surface: frozenset[str],
    list_surface: bool = False,
) -> list[str]:
    """Public names imported off ``door`` outside its sanctioned ``surface``."""
    out: list[str] = []
    for node in from_imports(tree):
        if node.module != door:
            continue
        for alias in node.names:
            if alias.name.startswith("_") or alias.name in surface:
                continue
            suffix = f" {sorted(surface)}" if list_surface else ""
            out.append(
                f"{relative_posix(path)}:{node.lineno}: {alias.name} is outside the "
                f"sanctioned {door} surface{suffix}"
            )
    return out


__all__ = [
    "TESTS_DIR_PATHS",
    "TESTS_PROOF_PATH",
    "door_tree_scope",
    "governed_import_offenders",
    "home_import_offenders",
    "surface_import_offenders",
]
