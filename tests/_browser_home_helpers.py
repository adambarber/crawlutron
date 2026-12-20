"""Shared source-inspection helpers for the browser-module home suites."""

from __future__ import annotations

import ast
import pathlib
import types

from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT

_ROOT = REPO_ROOT.resolve()


def source(module: types.ModuleType) -> str:
    """The module's source text, read through the tracked-file door."""
    origin = getattr(module, "__file__", None)
    assert isinstance(origin, str), f"{module.__name__} has no source file"
    path = pathlib.Path(origin).resolve()
    contents = discovered_files(_ROOT, path.relative_to(_ROOT).as_posix(), include_content=True)
    assert path in contents, f"{module.__name__} ({path}) is not a tracked file"
    return contents[path]


def own_definitions(tree: ast.Module) -> set[str]:
    """Every function and class the module's own body defines."""
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
