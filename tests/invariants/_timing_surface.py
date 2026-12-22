"""The shared surface of the no-time-as-oracle gates (#1608).

Which directories hold tests -- derived from the python-bearing roots, never a typed
list -- and the one re-binding walk both clause modules need.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache

from scripts.git_files import run_git
from tests._walk_primitives import canonical_tree_from_source, nodes_of, python_bearing_roots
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


@lru_cache(maxsize=4)
def surface_paths() -> tuple[pathlib.Path, ...]:
    """Every committed module path in each test home, enumerated without parsing."""
    homes = tuple(home.relative_to(REPO_ROOT).as_posix() for home in _test_homes())
    return tuple(REPO_ROOT / name for name, _blob in _index_entries(homes))


def _index_entries(homes: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    """``(path, blob)`` for every tracked Python file under a test home."""
    listing = run_git("ls-files", "-sz", root=REPO_ROOT)
    if listing is None:
        raise AssertionError("git could not enumerate the tracked tree")
    entries: list[tuple[str, str]] = []
    for record in listing.split(b"\0"):
        if not record:
            continue
        meta, _, raw_path = record.partition(b"\t")
        _mode, blob, _stage = meta.split()
        name = raw_path.decode()
        if name.endswith(".py") and any(name.startswith(f"{home}/") for home in homes):
            entries.append((name, blob.decode()))
    return tuple(entries)


def _index_sources(entries: tuple[tuple[str, str], ...]) -> tuple[tuple[pathlib.Path, str], ...]:
    """Read every entry's committed content in ONE batched git call."""
    request = "".join(f"{blob}\n" for _, blob in entries).encode()
    output = run_git("cat-file", "--batch", root=REPO_ROOT, input=request)
    if output is None:
        raise AssertionError("git could not read the index contents")
    sources: list[tuple[pathlib.Path, str]] = []
    position = 0
    for name, _blob in entries:
        newline = output.index(b"\n", position)
        header = output[position:newline].split()
        assert len(header) == 3 and header[1] == b"blob", f"unexpected index header for {name}: {header}"
        size = int(header[2])
        start = newline + 1
        sources.append((REPO_ROOT / name, output[start : start + size].decode()))
        position = start + size + 1
    return tuple(sources)


@lru_cache(maxsize=4)
def test_trees() -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """One shared read-only tree per COMMITTED module in every test home.

    The worktree is shared with sibling xdist workers, so a file caught mid-write
    would reach the parser half-written; the index is the content the run judges.
    """
    homes = tuple(home.relative_to(REPO_ROOT).as_posix() for home in _test_homes())
    trees = tuple(
        (path, canonical_tree_from_source(path, source))
        for path, source in _index_sources(_index_entries(homes))
    )
    if not trees:
        raise AssertionError("the timing surface enumerated no committed test modules: a vacuous pass")
    return trees


def scope(*, exclude: frozenset[str] = frozenset()) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """The gate's surface: every committed test-home module as (path, tree) pairs,
    minus a rule's own owner basenames. Trees come from the committed index, not
    the worktree, so detection is stable across uncommitted edits."""
    skip = frozenset(exclude)
    return tuple((path, tree) for path, tree in test_trees() if path.name not in skip)


def assignments(fn: ast.AST) -> Iterator[tuple[str, ast.expr | None]]:
    """Every single-name rebinding in ``fn``: ``x = value`` and ``x += value``."""
    for node in nodes_of(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            yield node.targets[0].id, node.value
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            yield node.target.id, node.value
