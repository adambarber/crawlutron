"""Shared AST lock-scope helpers for the pinned_dns lock discipline tests."""

from __future__ import annotations

import ast
import enum

_LOCK_NAME = "_DNS_LOCK"
_EXECUTOR_NAME = "_DNS_EXECUTOR"
_STATE = frozenset({"_dns_futures", "_dns_pending"})
_STATE_TARGET_DUMPS = frozenset(ast.dump(ast.Name(id=name, ctx=ast.Store())) for name in _STATE)
_LOCK_CONTEXT_DUMP = ast.dump(ast.Name(id=_LOCK_NAME, ctx=ast.Load()))
_LOCK_TARGET_DUMP = ast.dump(ast.Name(id=_LOCK_NAME, ctx=ast.Store()))
_EXECUTOR_SUBMIT_DUMP = ast.dump(ast.parse("_DNS_EXECUTOR.submit", mode="eval").body)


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
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if ast.dump(target) in _STATE_TARGET_DUMPS:
                found.add(id(target))
    return found


def _is_lock_with(node: ast.With) -> bool:
    """Whether a with statement's sole context is the module lock."""
    if len(node.items) != 1:
        return False
    return ast.dump(node.items[0].context_expr) == _LOCK_CONTEXT_DUMP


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
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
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
                elif ast.dump(func) == _EXECUTOR_SUBMIT_DUMP:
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
        if len(node.targets) != 1 or ast.dump(node.targets[0]) != _LOCK_TARGET_DUMP:
            continue
        value = node.value
        if not isinstance(value, ast.Call):
            continue
        func = value.func
        if not isinstance(func, ast.Attribute):
            continue
        owner = func.value
        if not isinstance(owner, ast.Name):
            continue
        return f"{owner.id}.{func.attr}"
    return None


def _lock_rebindings(tree: ast.Module) -> list[int]:
    """Every line where _DNS_LOCK is bound or deleted, bare or as an attribute."""
    found: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Name, ast.Attribute)):
            continue
        if not isinstance(node.ctx, (ast.Store, ast.Del)):
            continue
        name = node.id if isinstance(node, ast.Name) else node.attr
        if name == _LOCK_NAME:
            found.append(node.lineno)
    return sorted(found)
