"""Which tests the AST says can observe a version literal: the selection a release replay runs.

The walk starts at the derived test homes, so a literal in a fixture reaches its importers.
Every refusal is a ``RuntimeError``: the replay prints it as a crash and never as a verdict.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping, MutableMapping
from pathlib import Path

from scripts.walk_primitives import discovered_files, read_file_text
from utils.paths import get_test_roots

#: A string constant shaped like a released version: the only literal a release bump can reach.
VERSION_LITERAL = re.compile(r"\d+\.\d+\.\d+(?:[a-z]+\d*)?")


def swept_files(root: Path) -> tuple[Path, ...]:
    """Every git-tracked python file in the derived test homes, ordered so the sweep is reproducible."""
    found = [path for home in get_test_roots(root) for path in discovered_files(root / home, "*.py")]
    return tuple(sorted(found))


def _literals(tree: ast.Module) -> tuple[int, ...]:
    """The lines one module holds a version-shaped string literal on."""
    return tuple(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and VERSION_LITERAL.fullmatch(node.value)
    )


def _relative_base(path: Path, level: int) -> Path:
    """The package a relative import of ``level`` dots resolves against."""
    base = path.parent
    for _ in range(level - 1):
        base = base.parent
    return base


def _resolve(base: Path, dotted: str) -> tuple[Path, ...]:
    """The module file and package-init candidates a dotted name can point at."""
    if not dotted:
        return ()
    stem = base.joinpath(*dotted.split("."))
    return (stem.with_suffix(".py"), stem / "__init__.py")


def _import_targets(tree: ast.Module, path: Path, root: Path) -> set[Path]:
    """Every file this module imports, resolved the way ``sys.path`` would from ``root``."""
    targets: set[Path] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            base = _relative_base(path, node.level) if node.level else root
            module = [part for part in (node.module or "").split(".") if part]
            targets.update(_resolve(base, ".".join(module)))
            for alias in node.names:
                if alias.name != "*":
                    targets.update(_resolve(base, ".".join([*module, alias.name])))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                targets.update(_resolve(root, alias.name))
    return targets


def _parsed(files: Iterable[Path]) -> dict[Path, ast.Module]:
    """Every test-tree module's tree; one that does not parse is a copy that will not build."""
    trees: dict[Path, ast.Module] = {}
    for path in files:
        try:
            trees[path] = ast.parse(read_file_text(path))
        except SyntaxError as broken:
            raise RuntimeError(f"the copy could not be built: {path} does not parse: {broken}") from None
    return trees


def _importers(trees: Mapping[Path, ast.Module], root: Path) -> dict[Path, set[Path]]:
    """For each module, the modules that import it: the edges a literal travels back along."""
    known = set(trees)
    edges: MutableMapping[Path, set[Path]] = {path: set() for path in trees}
    for path, tree in trees.items():
        for target in _import_targets(tree, path, root) & known:
            edges[target].add(path)
    return dict(edges)


def _tainted(holders: Mapping[Path, tuple[int, ...]], edges: Mapping[Path, set[Path]]) -> set[Path]:
    """Every module that can observe a literal in ``holders``, transitively through ``edges``."""
    seen = set(holders)
    frontier = list(holders)
    while frontier:
        for importer in edges[frontier.pop()]:
            if importer not in seen:
                seen.add(importer)
                frontier.append(importer)
    return seen


def selected_files(root: Path) -> dict[Path, tuple[int, ...]]:
    """The tests that can observe a version literal, keyed by the literals their own file holds.

    A literal selects its own file; a literal-only fixture selects its importers transitively,
    which is the #2297 shape, and a tainted ``conftest`` selects its whole directory.
    """
    files = swept_files(root)
    trees = _parsed(files)
    holders = {path: lines for path, tree in trees.items() if (lines := _literals(tree))}
    tainted = _tainted(holders, _importers(trees, root))
    selected = {path: holders.get(path, ()) for path in tainted if path.name.startswith("test_")}
    for holder in tainted:
        if holder.name == "conftest.py":
            below = (path for path in files if path.parent.is_relative_to(holder.parent))
            for path in below:
                if path.name.startswith("test_"):
                    selected.setdefault(path, ())
    if not selected:
        raise RuntimeError("the AST selected no test file, so the replay would judge nothing")
    return {path: selected[path] for path in sorted(selected)}
