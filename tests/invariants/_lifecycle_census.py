"""Detector core for the lifecycle census: the walk, the three detectors, and probe helpers.

The censuses themselves (ratchet rows, bite matrices, door conformance) live in the sibling
``test_*`` modules; this module is the declared support surface they import from.
"""

from __future__ import annotations

import ast
import pathlib
from functools import cache

from tests._walk_primitives import SCAN_ROOTS, discovered_files
from tests.chokepoint_paths import REPO_ROOT, relative_posix
from tests.chokepoint_walks import (
    canonical_tree,
    nodes_of,
    offender_at,
    parent_map,
    parsed_source,
    resolved_call_name,
    resolved_expr_name,
)
from tests.invariants._lifecycle_door import (
    DOOR_TEST_FILES,
    PROBE_PATH,
    door_modules,
    is_door_file,
)
from tests.invariants._lifecycle_retire import retire_rows

_SPAWN_LEAVES = frozenset({"create_task", "ensure_future"})
_MONKEY_LEAVES = frozenset({"setattr", "setitem"})
_SEAM_TOKENS = (
    "shutdown",
    "close",
    "aclose",
    "cancel",
    "stop",
    "drain",
    "create_task",
    "ensure_future",
    "retire",
)
_NOOP_TOKENS = ("noop", "no_op", "null", "stub")
_MOCK_LEAVES = frozenset({"Mock", "MagicMock", "AsyncMock", "coroutine"})


def _leaf(call: ast.Call) -> str:
    func = call.func
    return getattr(func, "id", None) or getattr(func, "attr", None) or ""


def _call_name(tree: ast.Module, call: ast.Call) -> str:
    return resolved_call_name(tree, call)


def _resolved_leaf(tree: ast.Module, call: ast.Call) -> str:
    return _call_name(tree, call).rsplit(".", 1)[-1]


def _in_admitted(tree: ast.Module, node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    current = parents.get(id(node))
    while current is not None:
        if isinstance(current, ast.ClassDef) and "taskscope" in current.name.lower():
            return True
        if isinstance(current, (ast.With, ast.AsyncWith)):
            for item in current.items:
                context = item.context_expr
                name = (
                    _call_name(tree, context)
                    if isinstance(context, ast.Call)
                    else resolved_expr_name(tree, context)
                )
                if "taskscope" in name.lower().replace("_", ""):
                    return True
        current = parents.get(id(current))
    return False


def _spawn_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    relative = relative_posix(path)
    if is_door_file(relative) or relative in DOOR_TEST_FILES:
        return []
    parents = parent_map(tree)
    return [
        offender_at(path, node, "unmediated task spawn")
        for node in nodes_of(tree)
        if isinstance(node, ast.Call)
        and _resolved_leaf(tree, node) in _SPAWN_LEAVES
        and not _in_admitted(tree, node, parents)
    ]


def _retire_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    return retire_rows(tree, path, door_modules(_module_paths()))


def _literal(expr: ast.AST) -> str:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    return ""


def _is_noop(expr: ast.AST) -> bool:
    if isinstance(expr, ast.Name):
        return any(token in expr.id.lower() for token in _NOOP_TOKENS) or expr.id == "None"
    if isinstance(expr, ast.Constant):
        return expr.value is None or isinstance(expr.value, type(Ellipsis))
    if isinstance(expr, ast.Lambda):
        body = expr.body
        if isinstance(body, ast.Constant):
            return body.value is None or isinstance(body.value, type(Ellipsis))
        return isinstance(body, ast.Name) and body.id == "None"
    if isinstance(expr, ast.Call):
        return _leaf(expr) in _MOCK_LEAVES
    return False


def _is_bare_spawn_replacement(tree: ast.Module, expr: ast.AST) -> bool:
    if not isinstance(expr, ast.Name):
        return False
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == expr.id
        and any(
            isinstance(inner, ast.Call) and _resolved_leaf(tree, inner) in _SPAWN_LEAVES
            for inner in nodes_of(node)
        )
        for node in nodes_of(tree)
    )


def _substitution_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    offenders: list[str] = []
    for node in nodes_of(tree):
        if not isinstance(node, ast.Call) or len(node.args) < 3:
            continue
        name = _call_name(tree, node)
        if "monkeypatch" not in name.lower() or _leaf(node) not in _MONKEY_LEAVES:
            continue
        target = _literal(node.args[1]).lower()
        if not any(token in target for token in _SEAM_TOKENS):
            continue
        replacement = node.args[2]
        if _is_noop(replacement) or _is_bare_spawn_replacement(tree, replacement):
            offenders.append(offender_at(path, node, "lifecycle seam substituted"))
    return offenders


_DETECTORS = {
    "spawn": _spawn_offenders,
    "retire": _retire_offenders,
    "substitution": _substitution_offenders,
}
_GROUPS = ("load_bearing", "removable")


@cache
def _module_paths() -> tuple[pathlib.Path, ...]:
    """Every module the lifecycle detectors walk, resolved once per session."""
    return tuple(path for root in SCAN_ROOTS for path in discovered_files(REPO_ROOT / root, "*.py"))


def _group(relative: str) -> str:
    return "load_bearing" if "/src/" in f"/{relative}" else "removable"


@cache
def _measured() -> dict[str, int]:
    """All six ratchet rows in ONE walk: three detectors, six parametrized tests.

    Each test previously re-walked every module and re-ran every detector, so a
    six-row ratchet parsed and scanned the tree six times to answer six counts.
    """
    counts = {f"{kind}.{group}": 0 for kind in _DETECTORS for group in _GROUPS}
    for path in _module_paths():
        tree = canonical_tree(path)
        group = _group(relative_posix(path))
        for kind, detector in _DETECTORS.items():
            counts[f"{kind}.{group}"] += len(detector(tree, path))
    return counts


# Wider detection (receivers, import aliases, path doors) is the re-seed baseline; #2014 adds
# door cancel call sites by definition module (consumers counted, not condemned): 11/71.
_RATCHET = {
    "spawn.load_bearing": 10,
    "spawn.removable": 67,
    "retire.load_bearing": 11,
    "retire.removable": 71,
    "substitution.load_bearing": 0,
    # #1404: five blanket closer no-ops became recording, resource-releasing doubles.
    "substitution.removable": 1,
}


def _row_offenders(row: str) -> list[str]:
    kind, group = row.split(".")
    return [
        offender
        for path in _module_paths()
        if _group(relative_posix(path)) == group
        for offender in _DETECTORS[kind](canonical_tree(path), path)
    ]


def _probe(source: str, path: pathlib.Path = PROBE_PATH) -> dict[str, list[str]]:
    tree = parsed_source(source, filename=str(path))
    return {kind: detector(tree, path) for kind, detector in _DETECTORS.items()}
