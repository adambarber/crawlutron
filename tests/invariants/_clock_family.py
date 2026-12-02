"""Clock-family primitives shared by the #843 invariant detectors.

The wall-member set and the tests-tree walk are the two halves both sweeps
read; one home keeps the detectors from drifting apart (the #649 law).
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Iterator
from functools import cache

from tests._walk_primitives import canonical_tree
from tests.chokepoint_paths import REPO_ROOT

__all__ = [
    "CLOCK_HOME",
    "WALL_MEMBERS",
    "dotted_name",
    "from_imports",
    "from_time_imports",
    "module_roots",
    "single_target_assigns",
    "suite_trees",
    "wall_names",
    "wall_read",
]

CLOCK_HOME = REPO_ROOT / "tests" / "_clocks.py"

WALL_MEMBERS = frozenset({"perf_counter", "perf_counter_ns", "time", "time_ns"})


def dotted_name(node: ast.expr | None) -> str | None:
    """``time.monotonic`` as a dotted string; None for anything else.

    The shared chain decomposer both clock-family detectors read, so a renamed
    member is updated in one place (#649)."""
    if not isinstance(node, ast.Attribute):
        return None
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def wall_names(tree: ast.Module) -> set[str]:
    """Bare names bound to a wall-clock member (``from time import perf_counter``)."""
    return from_time_imports(tree, WALL_MEMBERS)


def _under(dotted: str, module: str) -> bool:
    """Whether ``dotted`` names ``module`` itself or a submodule of it."""
    return dotted == module or dotted.startswith(module + ".")


def from_imports(
    tree: ast.Module, modules: frozenset[str], members: frozenset[str] | None = None
) -> set[str]:
    """Local names bound via ``from <module>[.<sub>] import <member> [as x]`` at any scope.

    A dotted submodule is the same owner; ``members`` None binds every member."""
    return {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module is not None
        and any(_under(node.module, module) for module in modules)
        for alias in node.names
        if members is None or alias.name in members
    }


def from_time_imports(tree: ast.Module, members: frozenset[str]) -> set[str]:
    """Local names bound via ``from time import <member> [as x]`` at any scope."""
    return from_imports(tree, frozenset({"time"}), members)


def module_roots(tree: ast.Module, module: str) -> set[str]:
    """Local names that reach ``module``: ``import <module> [as alias]`` at any scope.

    ``import <module>.<sub>`` binds the root name, so the match is a dotted prefix."""
    return {
        alias.asname or alias.name.split(".", 1)[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if _under(alias.name, module)
    }


def wall_read(node: ast.expr, wall: set[str]) -> bool:
    """Whether ``node`` reads a wall clock: ``time.<member>()`` or a bare alias."""
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            return func.value.id == "time" and func.attr in WALL_MEMBERS
        return isinstance(func, ast.Name) and func.id in wall
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and (node.value.id == "time" and node.attr in WALL_MEMBERS)
    )


@cache
def suite_trees() -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """One shared read-only tree per module under tests/**; derived once, read everywhere."""
    return tuple(
        (path, canonical_tree(path))
        for path in sorted((REPO_ROOT / "tests").rglob("*.py"))
        if "__pycache__" not in path.parts
    )


def single_target_assigns(tree: ast.Module) -> Iterator[tuple[str, ast.Assign]]:
    """Every module-level ``X = <value>`` with one Name target."""
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            yield node.targets[0].id, node
