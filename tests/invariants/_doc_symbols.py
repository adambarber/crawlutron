"""App-symbol definitions for the doc-contract gates, shared from one support surface."""

from __future__ import annotations

import ast
import functools
import pathlib

from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import canonical_tree, discovered_files


@functools.cache
def _app_symbol_definitions(root: pathlib.Path = REPO_ROOT) -> dict[str, frozenset[str]]:
    """Every top-level name in crawlutron/safe_url packages, mapped to its defining module file."""
    definitions: dict[str, set[str]] = {}
    for pkg_root in (
        root / "packages" / "core" / "src" / "crawlutron",
        root / "packages" / "safe-url" / "src" / "safe_url",
    ):
        for path in discovered_files(pkg_root, "*.py"):
            tree = canonical_tree(path)
            relative = path.relative_to(root).as_posix()
            for node in tree.body:
                if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                    definitions.setdefault(node.name, set()).add(relative)
                elif isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            definitions.setdefault(target.id, set()).add(relative)
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    definitions.setdefault(node.target.id, set()).add(relative)
    return {name: frozenset(modules) for name, modules in definitions.items()}
