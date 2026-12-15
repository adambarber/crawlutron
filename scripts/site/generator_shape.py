"""Which modules render an owned document, classified by the write and never by a name.

A generator exposes ``main`` and writes a declared document through a door, open or helper;
a placeholder binding beside a ``main`` that writes nothing is not one.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping

from scripts.site.declarations import declared_documents

ENTRY_POINT = "main"
WRITE_ATTRS = frozenset({"write_text", "write_bytes"})
DOORS = frozenset({"checker", "compare_or_render"})
PATH_CLASSES = frozenset({"Path", "PurePath", "PosixPath"})
WRITE_MODE_FLAGS = frozenset("wax+")
FunctionDef = ast.FunctionDef | ast.AsyncFunctionDef
Scope = str | None
_Context = tuple[
    Mapping[str, ast.expr],
    Mapping[str, FunctionDef],
    frozenset[str],
    set[tuple[Scope, str]],
]


def _bindings(tree: ast.Module) -> dict[str, ast.expr]:
    """Module-level values bound by assignment or annotation, last write wins."""
    bound: dict[str, ast.expr] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    bound[target.id] = node.value
                elif isinstance(target, (ast.Tuple, ast.List)):
                    for item in target.elts:
                        if isinstance(item, ast.Name):
                            bound[item.id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
            bound[node.target.id] = node.value
    return bound


def _functions(tree: ast.Module) -> dict[str, FunctionDef]:
    """Top-level functions, so taint can cross helper calls."""
    return {
        node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _normal(path: str) -> str:
    """One repo-relative path spelling without a leading slash or dot segment."""
    text = path.replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.lstrip("/")


def _path_values(expr: ast.expr, context: _Context, seen: frozenset[str] = frozenset()) -> set[str]:
    """Repo-relative path suffixes an expression can resolve to, best effort."""
    bindings, functions, _, _ = context
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return {_normal(expr.value)} if expr.value else set()
    if isinstance(expr, ast.Name):
        if expr.id in seen or expr.id not in bindings:
            return set()
        return _path_values(bindings[expr.id], context, seen | {expr.id})
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div):
        left = _path_values(expr.left, context, seen)
        right = _path_values(expr.right, context, seen)
        if not left:
            return right
        if not right:
            return left
        return {_normal(f"{prefix}/{suffix}") for prefix in left for suffix in right}
    if isinstance(expr, ast.Call):
        func = expr.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name in PATH_CLASSES:
            out: set[str] = set()
            for arg in expr.args:
                out |= _path_values(arg, context, seen)
            return out
        if isinstance(func, ast.Name) and func.id in functions and func.id not in seen:
            out = set()
            for node in ast.walk(functions[func.id]):
                if isinstance(node, ast.Return) and node.value is not None:
                    out |= _path_values(node.value, context, seen | {func.id})
            return out
        return set()
    if isinstance(expr, ast.BoolOp):
        out = set()
        for value in expr.values:
            out |= _path_values(value, context, seen)
        return out
    if isinstance(expr, ast.IfExp):
        return _path_values(expr.body, context, seen) | _path_values(expr.orelse, context, seen)
    return set()


def _names(expr: ast.AST) -> Iterable[ast.Name]:
    """Every name loaded under an expression."""
    return (node for node in ast.walk(expr) if isinstance(node, ast.Name))


def _scope_nodes(root: ast.Module | FunctionDef) -> Iterable[ast.AST]:
    """Every node owned by one scope, never descending into nested function definitions."""
    if isinstance(root, (ast.FunctionDef, ast.AsyncFunctionDef)):
        yield root
    for statement in root.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        yield from ast.walk(statement)


def _write_mode_is_open(call: ast.Call) -> bool:
    """Whether an ``open`` call carries a write mode flag in its second argument."""
    if len(call.args) < 2 or not isinstance(call.args[1], ast.Constant):
        return False
    mode = call.args[1].value
    return isinstance(mode, str) and any(flag in WRITE_MODE_FLAGS for flag in mode)


def _scoped_nodes(tree: ast.Module, context: _Context) -> Iterable[tuple[Scope, ast.AST]]:
    """Every node in the module scope and each top-level function scope."""
    _, functions, _, _ = context
    scopes: list[tuple[Scope, ast.Module | FunctionDef]] = [(None, tree), *functions.items()]
    for scope, root in scopes:
        for node in _scope_nodes(root):
            yield scope, node


def _reaches(expr: ast.expr, scope: Scope, context: _Context) -> bool:
    """Whether an expression can carry a declared document path in one scope."""
    _, _, documents, tainted = context
    if _path_values(expr, context) & documents:
        return True
    return any((scope, name.id) in tainted or (None, name.id) in tainted for name in _names(expr))


def _tainted_names(tree: ast.Module, context: _Context) -> None:
    """Seed module-level document bindings, then propagate taint to a fixed point."""
    bindings, _, documents, tainted = context
    tainted.update((None, name) for name in bindings if _path_values(bindings[name], context) & documents)
    changed = True
    while changed:
        changed = False
        for scope, node in _scoped_nodes(tree, context):
            changed |= _propagate(node, scope, context)


def _propagate(node: ast.AST, scope: Scope, context: _Context) -> bool:
    """Add taint edges from one assignment or call, returning True when one is new."""
    _, functions, _, tainted = context
    added = False
    if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
        value = node.value
        if value is None or not _reaches(value, scope, context):
            return False
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            for name in _names(target):
                if (scope, name.id) not in tainted:
                    tainted.add((scope, name.id))
                    added = True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        callee = functions.get(node.func.id)
        if callee is None:
            return added
        params = [arg.arg for arg in (*callee.args.posonlyargs, *callee.args.args, *callee.args.kwonlyargs)]
        pairs = [
            (params[index], arg)
            for index, arg in enumerate(node.args)
            if index < len(params) and _reaches(arg, scope, context)
        ]
        pairs.extend(
            (keyword.arg, keyword.value)
            for keyword in node.keywords
            if keyword.arg in params and _reaches(keyword.value, scope, context)
        )
        for param, _value in pairs:
            if (callee.name, param) not in tainted:
                tainted.add((callee.name, param))
                added = True
    return added


def _write_act(node: ast.Call, scope: Scope, context: _Context) -> bool:
    """Whether one call writes a declared document through a write, open or door."""
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr in WRITE_ATTRS:
        return _reaches(func.value, scope, context)
    if isinstance(func, ast.Name) and func.id in DOORS:
        key = "default" if func.id == "checker" else "path"
        for keyword in node.keywords:
            if keyword.arg == key:
                return _reaches(keyword.value, scope, context)
        return False
    if isinstance(func, ast.Name) and func.id == "open" and _write_mode_is_open(node):
        return bool(node.args) and _reaches(node.args[0], scope, context)
    return False


def binds_a_document(source: str, documents: Iterable[str] | None = None) -> bool:
    """True when a module exposes ``main`` and writes a declared document path.

    ``documents`` is the declared roster (``scripts.site.declarations.declared_documents()``);
    omitted, it is read from the repository so the structural sweep needs no caller plumbing.
    """
    tree = ast.parse(source)
    bindings = _bindings(tree)
    if ENTRY_POINT not in bindings and not any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == ENTRY_POINT
        for node in tree.body
    ):
        return False
    roster = frozenset(
        _normal(path) for path in (documents if documents is not None else declared_documents())
    )
    if not roster:
        return False
    context: _Context = (bindings, _functions(tree), roster, set())
    _tainted_names(tree, context)
    for scope, node in _scoped_nodes(tree, context):
        if isinstance(node, ast.Call) and _write_act(node, scope, context):
            return True
    return False
