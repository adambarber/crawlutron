"""Lock-scope detectors: no slow work lexically inside ``with self._lock:``.

Both cache and job-store waves assert the same shape -- a named call must sit
outside the lock block -- so one detector serves both instead of two copies.
"""

import ast
import pathlib

from tests._walk_primitives import canonical_tree
from tests.chokepoint_paths import REPO_ROOT


def _call_name(call: ast.Call) -> str | None:
    """The bare name of a call's callee, attribute or identifier."""
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return None


def _functions_named(tree: ast.Module, function_names: tuple[str, ...]) -> list[ast.FunctionDef]:
    return [
        node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name in function_names
    ]


def _call_offenders(path: str, root: ast.AST, call_names: tuple[str, ...], suffix: str) -> list[str]:
    offenders: list[str] = []
    for call in ast.walk(root):
        if not isinstance(call, ast.Call):
            continue
        name = _call_name(call)
        if name in call_names:
            offenders.append(f"{path}:{call.lineno}: {name}() runs {suffix}")
    return offenders


def calls_inside_self_lock(
    path: str, function_names: tuple[str, ...], call_names: tuple[str, ...]
) -> list[str]:
    """Calls named in ``call_names`` under ``with self._lock:`` in the named functions.

    Paths are repo-relative; the file is canonical_tree from disk so the assertion
    reads the live source rather than a stale import."""
    tree: ast.Module = canonical_tree(REPO_ROOT / path)
    offenders: list[str] = []
    for node in _functions_named(tree, function_names):
        for child in ast.walk(node):
            if not isinstance(child, ast.With):
                continue
            if not any(
                isinstance(item.context_expr, ast.Attribute) and item.context_expr.attr == "_lock"
                for item in child.items
            ):
                continue
            offenders.extend(_call_offenders(path, child, call_names, "under self._lock"))
    return offenders


def calls_in_function(path: str, function_name: str, call_names: tuple[str, ...]) -> list[str]:
    """Calls named in ``call_names`` anywhere in the body of one function."""
    tree: ast.Module = canonical_tree(REPO_ROOT / path)
    offenders: list[str] = []
    for node in _functions_named(tree, (function_name,)):
        offenders.extend(_call_offenders(path, node, call_names, f"in {function_name}()"))
    return offenders


def public_path(relative: str) -> pathlib.Path:
    return REPO_ROOT / relative
