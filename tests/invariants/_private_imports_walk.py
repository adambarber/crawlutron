"""The AST walk behind the private-imports gate: a reach resolves to an app name.

Every helper here answers one question -- which ``crawlutron`` name does this
test-tree expression reach -- so the Rule definitions stay policy, not parsing.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator

from tests.chokepoint_walks import (
    assignment_targets,
    from_imports,
    nodes_of,
    resolved_expr_name,
)

# The three spellings by which the suite substitutes a private name. All three are in live use:
# ``monkeypatch.setattr`` (112 sites), ``unittest.mock.patch.object`` (3) and ``monkeypatch.delattr`` (1).
_PATCH_CALLS = frozenset({"setattr", "object", "delattr"})


def _app_class_instances(tree: ast.Module) -> dict[str, str]:
    """``local -> app class path`` for identifiers typed as a ``crawlutron`` class.

    An instance-private reach (``cache._index``) names no module, so only a
    base whose type names a ``crawlutron`` class can pin it to that class' home."""
    typed: dict[str, str] = {}
    for node in nodes_of(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg in node.args.args + node.args.kwonlyargs + node.args.posonlyargs:
                if arg.annotation is not None and isinstance(arg.annotation, ast.Name):
                    home = resolved_expr_name(tree, arg.annotation)
                    if home.startswith("crawlutron."):
                        typed[arg.arg] = home
    for node in nodes_of(tree):
        if not isinstance(node, ast.AnnAssign) or isinstance(node.target, ast.Attribute):
            continue
        if isinstance(node.target, ast.Name) and isinstance(node.annotation, ast.Name):
            home = resolved_expr_name(tree, node.annotation)
            if home.startswith("crawlutron."):
                typed[node.target.id] = home
    for node in nodes_of(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or not isinstance(node.value, ast.Call):
            continue
        home = resolved_expr_name(tree, node.value.func)
        if not home.startswith("crawlutron."):
            continue
        # A call result is an crawlutron-class instance only when the callee is a class
        # name; PascalCase is the tree's class convention.
        if home.rsplit(".", 1)[-1][:1].islower():
            continue
        for target in assignment_targets(node):
            if isinstance(target, ast.Name):
                typed.setdefault(target.id, home)
    return typed


def _instance_private_key(tree: ast.Module, node: ast.Attribute, instances: dict[str, str]) -> str:
    """Class-qualified reach key for ``inst._private`` on an crawlutron-class instance.

    ``cache._index`` with ``cache: ContentCache`` is the same weld as
    ``ContentCache._index``, so the key must share the class' ledger row."""
    if not node.attr.startswith("_") or node.attr.startswith("__"):
        return ""
    if not isinstance(node.value, ast.Name):
        return ""
    home = instances.get(node.value.id)
    if not home:
        return ""
    return f"{home}.{node.attr}"


def _attribute_reach_keys(tree: ast.Module, instances: dict[str, str]) -> Iterator[tuple[str, int]]:
    """Resolved reach key and line for every private crawlutron attribute read.

    An instance base resolves to its class home via ``_instance_private_key``;
    any other base falls through to the import-resolved dotted name."""
    for node in nodes_of(tree):
        if not isinstance(node, ast.Attribute) or node.attr.startswith("__"):
            continue
        key = _instance_private_key(tree, node, instances) or resolved_expr_name(tree, node)
        if key:
            yield key, node.lineno


def _private_app_names(tree: ast.Module) -> dict[str, int]:
    """``"module.name" -> lineno`` for every private ``crawlutron`` name the file reaches.

    Import, bound module object, instance attribute and ``setattr`` (both
    orders) all resolve to one key; non-``crawlutron`` targets are skipped."""
    found: dict[str, int] = {}
    instances = _app_class_instances(tree)

    def record(key: str, lineno: int) -> None:
        module, _, name = key.rpartition(".")
        if module.startswith("crawlutron") and name.startswith("_") and not name.startswith("__"):
            found.setdefault(key, lineno)

    from_nodes: tuple[ast.ImportFrom, ...] = from_imports(tree)
    for import_node in from_nodes:
        if not import_node.module or not import_node.module.startswith("crawlutron") or import_node.level:
            continue
        for alias in import_node.names:
            record(f"{import_node.module}.{alias.name}", import_node.lineno)
    for key, lineno in _attribute_reach_keys(tree, instances):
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
