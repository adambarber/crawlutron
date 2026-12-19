"""Shared AST lock-scope helpers for the pinned_dns lock discipline tests."""

from __future__ import annotations

import ast
import enum

_LOCK_NAME = "_DNS_LOCK"
_EXECUTOR_NAME = "_DNS_EXECUTOR"
_STATE = frozenset({"_dns_futures", "_dns_pending"})


class _Violation(enum.Enum):
    """The structural lock-discipline violation an AST guard found."""

    STATE = enum.auto()
    SUBMIT = enum.auto()
    CALLBACK = enum.auto()
    CANCEL = enum.auto()


_LOCKED_CALLS: dict[str, tuple[_Violation, str]] = {
    "add_done_callback": (_Violation.CALLBACK, "add_done_callback"),
    "cancel": (_Violation.CANCEL, "cancel"),
}


def _module_targets(tree: ast.Module) -> set[int]:
    """Ids of top-level assignment targets that define the protected state."""
    found: set[int] = set()
    for node in tree.body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.AnnAssign):
            targets.append(node.target)
        elif isinstance(node, ast.Assign):
            targets.extend(node.targets)
        for target in targets:
            if isinstance(target, ast.Name) and target.id in _STATE:
                found.add(id(target))
    return found


def _is_lock_with(node: ast.With) -> bool:
    """Whether a with statement's context is the module lock."""
    return any(
        isinstance(item.context_expr, ast.Name) and item.context_expr.id == _LOCK_NAME for item in node.items
    )


def _lock_scope_offenders(tree: ast.Module) -> list[tuple[_Violation, str]]:
    """Every state access outside ``with _DNS_LOCK:`` and any locked call."""
    allowed = _module_targets(tree)
    offenders: list[tuple[_Violation, str]] = []

    def visit(node: ast.AST, inside: bool) -> None:
        if isinstance(node, ast.With):
            locked = inside or _is_lock_with(node)
            for item in node.items:
                visit(item.context_expr, inside)
                if item.optional_vars is not None:
                    visit(item.optional_vars, inside)
            for stmt in node.body:
                visit(stmt, locked)
            return
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            body = node.body if isinstance(node.body, list) else [node.body]
            body_ids = {id(child) for child in body}
            for child in ast.iter_child_nodes(node):
                if id(child) not in body_ids:
                    visit(child, inside)
            for child in body:
                visit(child, False)
            return
        if isinstance(node, ast.Call) and inside:
            func = node.func
            if isinstance(func, ast.Attribute):
                locked_call = _LOCKED_CALLS.get(func.attr)
                if locked_call is not None:
                    kind, label = locked_call
                    offenders.append((kind, f"{node.lineno}: {label} inside with {_LOCK_NAME}"))
                elif (
                    func.attr == "submit"
                    and isinstance(func.value, ast.Name)
                    and func.value.id == _EXECUTOR_NAME
                ):
                    offenders.append(
                        (
                            _Violation.SUBMIT,
                            f"{node.lineno}: {_EXECUTOR_NAME}.submit inside with {_LOCK_NAME}",
                        )
                    )
        if isinstance(node, ast.Name) and node.id in _STATE and not inside and id(node) not in allowed:
            offenders.append(
                (_Violation.STATE, f"{node.lineno}: {node.id} accessed outside with {_LOCK_NAME}")
            )
        for child in ast.iter_child_nodes(node):
            visit(child, inside)

    visit(tree, False)
    return offenders


def _lock_constructor(tree: ast.Module) -> str | None:
    """The dotted constructor assigned to the module lock."""
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == _LOCK_NAME for t in node.targets):
            continue
        value = node.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
            owner = value.func.value
            if isinstance(owner, ast.Name):
                return f"{owner.id}.{value.func.attr}"
    return None


def _lock_rebindings(tree: ast.Module) -> list[int]:
    """Every line where _DNS_LOCK is bound or deleted, bare or as an attribute."""
    found: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Name, ast.Attribute)) or not isinstance(node.ctx, (ast.Store, ast.Del)):
            continue
        if (node.id if isinstance(node, ast.Name) else node.attr) == _LOCK_NAME:
            found.append(node.lineno)
    return sorted(found)
