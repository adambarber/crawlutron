"""The retire plane: raw cancels, status-plane bypasses, wait_for waits and door consumers.

A retirement must go through a lifecycle door, so this plane counts both the sites that do the
work directly and the door consumers the census pins by file and line.
"""

from __future__ import annotations

import ast
import pathlib

from tests.chokepoint_paths import relative_posix
from tests.chokepoint_walks import (
    nodes_of,
    offender_at,
    resolved_call_name,
    resolved_expr_name,
    single_target_name_assignments,
)
from tests.invariants._lifecycle_door import (
    DOOR_TEST_FILES,
    DoorFacts,
    _door_rows_with_facts,
    is_door_file,
)

#: Receivers whose ``.cancel()``/``.wait_for()`` retires a real task rather than a timer.
BAN_RECEIVERS = ("task", "runner", "handler", "probe", "fetch", "forward", "closing_task")
#: Receivers that are legitimate cancellation targets, so they never earn a row.
NARROW_RECEIVERS = ("timer", "future", "concurrent_future")


def alias_names(tree: ast.Module) -> dict[str, str]:
    """Every ``name = <resolved expr>`` binding, lower-cased, for receiver matching."""
    aliases: dict[str, str] = {}
    for node, name in single_target_name_assignments(nodes_of(tree), lambda _: True):
        resolved = resolved_expr_name(tree, node.value).lower()
        if resolved:
            aliases[name] = resolved
    return aliases


def _base_expr(expr: ast.expr) -> ast.expr:
    if isinstance(expr, ast.Subscript):
        return _base_expr(expr.value)
    return expr


def _banned_receiver(name: str) -> bool:
    return any(token in name for token in BAN_RECEIVERS) and not any(
        token in name for token in NARROW_RECEIVERS
    )


def banned_expr(tree: ast.Module, expr: ast.expr, aliases: dict[str, str]) -> bool:
    """Does ``expr`` name a task-shaped receiver under any spelling or alias?"""
    base = _base_expr(expr)
    if isinstance(base, ast.Call):
        return _banned_receiver(resolved_call_name(tree, base).rsplit(".", 1)[-1].lower())
    if _banned_receiver(resolved_expr_name(tree, base).lower()):
        return True
    alias = aliases.get(base.id) if isinstance(base, ast.Name) else None
    return bool(alias and _banned_receiver(alias))


def _leaf(node: ast.Call) -> str:
    return getattr(node.func, "id", None) or getattr(node.func, "attr", None) or ""


def status_bypass(node: ast.Call) -> bool:
    """``set_status("CANCELLED")`` written past the door is a status-plane bypass."""
    if _leaf(node) != "set_status":
        return False
    values = [*node.args, *(keyword.value for keyword in node.keywords)]
    return any("CANCELLED" in ast.unparse(value).upper() for value in values)


def _wait_for_retirement(tree: ast.Module, node: ast.Call, aliases: dict[str, str]) -> bool:
    if _leaf(node) != "wait_for" or not node.args:
        return False
    return banned_expr(tree, node.args[0], aliases)


def base_retire_rows(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Every raw retirement in one module that skips a lifecycle door."""
    relative = relative_posix(path)
    if is_door_file(relative) or relative in DOOR_TEST_FILES:
        return []
    aliases = alias_names(tree)
    rows: list[str] = []
    for node in nodes_of(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        bare_cancel = (
            isinstance(func, ast.Attribute)
            and func.attr == "cancel"
            and banned_expr(tree, func.value, aliases)
        )
        if bare_cancel:
            rows.append(offender_at(path, node, "bare lifecycle cancel"))
        elif "job_store" not in relative and status_bypass(node):
            rows.append(offender_at(path, node, "status-plane bypass"))
        elif _wait_for_retirement(tree, node, aliases):
            rows.append(offender_at(path, node, "wait_for as retirement"))
    return rows


def retire_rows(tree: ast.Module, path: pathlib.Path, facts: DoorFacts) -> list[str]:
    """Every retirement that skips a lifecycle door, plus every door consumer, in one pass."""
    return [*base_retire_rows(tree, path), *_door_rows_with_facts(tree, path, facts)]
