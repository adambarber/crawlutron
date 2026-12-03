"""The shared surface of the no-time-as-oracle gates (#1608).

Which directories hold tests -- derived from the python-bearing roots, never a typed
list -- and the one re-binding walk both clause modules need.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cache

from tests._walk_primitives import canonical_tree, nodes_of, python_bearing_roots
from tests.chokepoint_paths import REPO_ROOT

#: The suite's harness module: it is the thing that dispatches sleeps, not a test.
HARNESS = "conftest.py"


@dataclass
class Clocks:
    """The clock bindings one module can reach, and the names now holding a duration."""

    roots: set[str]
    names: set[str]
    elapsed: set[str] = field(default_factory=set)


def _test_home(base: pathlib.Path) -> bool:
    """Whether ``base`` is a test home: ``tests/`` itself or a member's own ``tests/``."""
    return base.name == "tests"


def _test_homes() -> tuple[pathlib.Path, ...]:
    """Every directory whose modules are tests, derived from the python-bearing roots."""
    homes = [REPO_ROOT / root for root in python_bearing_roots() if _test_home(REPO_ROOT / root)]
    for root in python_bearing_roots():
        base = REPO_ROOT / root
        if _test_home(base):
            continue
        homes.extend(path for path in sorted(base.rglob("tests")) if path.is_dir())
    return tuple(dict.fromkeys(homes))


@cache
def test_trees() -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """One shared read-only tree per module in every test home, walked once."""
    return tuple(
        (path, canonical_tree(path))
        for home in _test_homes()
        for path in sorted(home.rglob("*.py"))
        if "__pycache__" not in path.parts
    )


def scope(*, exclude: frozenset[str]) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """The gate's surface: every test-home module, minus a rule's own owner basenames."""
    return tuple((path, tree) for path, tree in test_trees() if path.name not in exclude)


def assignments(fn: ast.AST) -> Iterator[tuple[str, ast.expr | None]]:
    """Every single-name rebinding in ``fn``: ``x = value`` and ``x += value``."""
    for node in nodes_of(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            yield node.targets[0].id, node.value
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            yield node.target.id, node.value
