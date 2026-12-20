"""The AST walk behind the private-imports gate: a reach resolves to an app name.

getattr/setattr/delattr literals fold in; attrgetter and vars(x)["_priv"] stay
the stated hole. Instance reaches are per-function, same-module classes qualified.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator

ReachInstances = dict[tuple[int | None, str], str]

from tests._walk_primitives import enclosing_function, parent_map
from tests.chokepoint_walks import (
    assignment_targets,
    from_imports,
    nodes_of,
    resolved_expr_name,
)

# The three spellings by which the suite substitutes a private name. All three are in live use:
# ``monkeypatch.setattr`` (112 sites), ``unittest.mock.patch.object`` (3) and ``monkeypatch.delattr`` (1).
_PATCH_CALLS = frozenset({"setattr", "object", "delattr"})

#: The attribute-substitution family whose literal second argument is a reach by name.
_LITERAL_ATTRIBUTE_FAMILY = frozenset({"getattr", "setattr", "delattr"})

#: The scope key of a local declared outside any function (module level, class bodies).
_MODULE_SCOPE: int | None = None


def _typed_locals(
    tree: ast.Module, module: str | None, parents: dict[int, ast.AST]
) -> dict[tuple[int | None, str], str]:
    """``(enclosing function id, local) -> app class path`` for every typed identifier.

    Keyed by scope: a module-wide map lets a sibling's ``client: PooledClient`` type
    an unrelated ``client``. ``module`` qualifies the file's own classes too."""
    typed: dict[tuple[int | None, str], str] = {}

    def scope_of(node: ast.AST) -> int | None:
        owner = enclosing_function(node, parents)
        return id(owner) if owner is not None else _MODULE_SCOPE

    def remember(node: ast.AST, local: str, annotation: ast.expr) -> None:
        home = resolved_expr_name(tree, annotation, module=module)
        if home.startswith("crawlutron."):
            typed.setdefault((scope_of(node), local), home)

    for node in nodes_of(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg in node.args.args + node.args.kwonlyargs + node.args.posonlyargs:
                if arg.annotation is not None and isinstance(arg.annotation, ast.Name):
                    remember(arg, arg.arg, arg.annotation)
    for node in nodes_of(tree):
        if not isinstance(node, ast.AnnAssign) or isinstance(node.target, ast.Attribute):
            continue
        if isinstance(node.target, ast.Name) and isinstance(node.annotation, ast.Name):
            remember(node, node.target.id, node.annotation)
    for node in nodes_of(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or not isinstance(node.value, ast.Call):
            continue
        home = resolved_expr_name(tree, node.value.func, module=module)
        if not home.startswith("crawlutron."):
            continue
        # A call result is an crawlutron-class instance only when the callee is a class
        # name; PascalCase is the tree's class convention.
        if home.rsplit(".", 1)[-1][:1].islower():
            continue
        for target in assignment_targets(node):
            if isinstance(target, ast.Name):
                typed.setdefault((scope_of(node), target.id), home)
    return typed


def _instance_home(
    instances: dict[tuple[int | None, str], str],
    parents: dict[int, ast.AST],
    node: ast.AST,
    local: str,
) -> str:
    """The app class path bound to ``local`` in ``node``'s scope chain, or "".

    The chain is walked outward so a closure reaches its enclosing function's
    locals, never a sibling function's."""
    scope = enclosing_function(node, parents)
    while True:
        home = instances.get((id(scope) if scope is not None else _MODULE_SCOPE, local))
        if home:
            return home
        if scope is None:
            return ""
        scope = enclosing_function(scope, parents)


def _instance_home_for(
    base: ast.expr,
    attr: str,
    instances: dict[tuple[int | None, str], str],
    parents: dict[int, ast.AST],
) -> str:
    """The app class home of a private member reached on ``base``, or "".

    ``cache._index`` with ``cache: ContentCache`` is the same weld as
    ``ContentCache._index``, so the key must share the class' ledger row."""
    if not attr.startswith("_") or attr.startswith("__"):
        return ""
    if not isinstance(base, ast.Name):
        return ""
    return _instance_home(instances, parents, base, base.id)


def _attribute_reach_keys(tree: ast.Module, instances: ReachInstances) -> Iterator[tuple[str, int]]:
    """Resolved reach key and line for every private crawlutron attribute read.

    An instance base resolves to its class home via ``_instance_private_key``;
    any other base falls through to the import-resolved dotted name."""
    parents = parent_map(tree)
    for node in nodes_of(tree):
        if not isinstance(node, ast.Attribute) or node.attr.startswith("__"):
            continue
        home = _instance_home_for(node.value, node.attr, instances, parents)
        key = f"{home}.{node.attr}" if home else resolved_expr_name(tree, node)
        if key:
            yield key, node.lineno


def _literal_attribute(call: ast.Call) -> str:
    """The literal name argument of ``getattr/setattr/delattr``, or "" for anything else."""
    callee = call.func
    spelling = callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "")
    if spelling not in _LITERAL_ATTRIBUTE_FAMILY or len(call.args) < 2:
        return ""
    name = call.args[1]
    if isinstance(name, ast.Constant) and isinstance(name.value, str):
        return name.value
    return ""


def _getattr_reach_keys(tree: ast.Module, instances: ReachInstances) -> Iterator[tuple[str, int]]:
    """Resolved reach key and line for every literal-named attribute-substitution call.

    ``getattr(engine, "_x")`` spells what ``engine._x`` does; attrgetter and
    ``vars(x)["_x"]`` compute it at runtime and are the stated dynamic hole."""
    parents = parent_map(tree)
    for node in nodes_of(tree):
        if not isinstance(node, ast.Call):
            continue
        attr = _literal_attribute(node)
        if not attr:
            continue
        base = node.args[0]
        target = _instance_home_for(base, attr, instances, parents) or resolved_expr_name(tree, base)
        if target:
            yield f"{target}.{attr}", node.lineno


def _cross_module_reach_keys(tree: ast.Module, module: str) -> Iterator[tuple[str, int]]:
    """Reach keys for the app-module rule: attributes by spelling, getattr by type.

    An attribute read names its base's module in its own spelling; a getattr call
    does not, so its literal name is attributable only through the instance's class.
    """
    yield from _attribute_reach_keys(tree, {})
    yield from _getattr_reach_keys(tree, _typed_locals(tree, module, parent_map(tree)))


def _private_app_names(tree: ast.Module) -> dict[str, int]:
    """``"module.name" -> lineno`` for every private ``crawlutron`` name the file reaches.

    Import, module object, instance attribute, getattr and setattr all resolve to
    one key; a class the file defines is its own double here, never an app class."""
    found: dict[str, int] = {}
    instances = _typed_locals(tree, None, parent_map(tree))

    def record(key: str, lineno: int) -> None:
        module_name, _, name = key.rpartition(".")
        if module_name.startswith("crawlutron") and name.startswith("_") and not name.startswith("__"):
            found.setdefault(key, lineno)

    from_nodes: tuple[ast.ImportFrom, ...] = from_imports(tree)
    for import_node in from_nodes:
        if not import_node.module or not import_node.module.startswith("crawlutron") or import_node.level:
            continue
        for alias in import_node.names:
            record(f"{import_node.module}.{alias.name}", import_node.lineno)
    for key, lineno in _attribute_reach_keys(tree, instances):
        record(key, lineno)
    for key, lineno in _getattr_reach_keys(tree, instances):
        record(key, lineno)
    reached: tuple[ast.AST, ...] = nodes_of(tree)
    for node in reached:
        if not isinstance(node, ast.Call) or len(node.args) < 2:
            continue
        callee = node.func
        spelling = callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "")
        if spelling not in _PATCH_CALLS:
            continue
        target = resolved_expr_name(tree, node.args[0])
        literal = node.args[1]
        if isinstance(literal, ast.Constant) and isinstance(literal.value, str) and target:
            record(f"{target}.{literal.value}", node.lineno)
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            record(first.value, node.lineno)
    return found
