"""Which modules render an owned document, classified by the write and never by a name.

A generator exposes ``main`` and either writes through a shared door or writes a document it
bound at module level; a placeholder binding beside a ``main`` that writes nothing is not one.
"""

from __future__ import annotations

import ast

#: The entry point a generator exposes; ``checker(...)`` binds it, so an assignment counts.
ENTRY_POINT = "main"
#: Attributes that rewrite one document in place: the act a generator exists to perform.
WRITE_ATTRS = frozenset({"write_text", "write_bytes"})
#: The shared write doors: a module built on one writes through the door's own code.
DOORS = frozenset({"checker", "compare_or_render"})
#: Extensions of a document a person reads; a cache, a status file and a lock are none of them.
DOCUMENT_SUFFIXES = (".md", ".py")


def _bindings(tree: ast.Module) -> dict[str, ast.expr]:
    """Every module-level name bound to an expression, so a constant's value can be read."""
    bound: dict[str, ast.expr] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            value = node.value
            for target in node.targets:
                if isinstance(target, ast.Name):
                    bound[target.id] = value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
            bound[node.target.id] = node.value
    return bound


def _is_document(value: ast.expr) -> bool:
    """Whether a bound value is a literal path to a markdown or Python document."""
    return any(
        isinstance(item, ast.Constant)
        and isinstance(item.value, str)
        and item.value.lower().endswith(DOCUMENT_SUFFIXES)
        for item in ast.walk(value)
    )


def _owned(tree: ast.Module) -> set[str]:
    """The module-level names that hold a document this module renders."""
    return {name for name, value in _bindings(tree).items() if _is_document(value)}


def _spread(tree: ast.Module, owned: set[str]) -> set[str]:
    """Grow ``owned`` by assignment flow, to a fixpoint: ``path = document or DOC`` counts."""
    grown = set(owned)
    while True:
        before = len(grown)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                value = node.value
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                read = {item.id for item in ast.walk(value) if isinstance(item, ast.Name)}
                if read & grown:
                    grown.update(target.id for target in targets if isinstance(target, ast.Name))
        if len(grown) == before:
            return grown


def _writes_owned(tree: ast.Module) -> bool:
    """Whether any write receiver traces to a document this module bound."""
    owned = _spread(tree, _owned(tree))
    return any(
        isinstance(node.func, ast.Attribute)
        and node.func.attr in WRITE_ATTRS
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in owned
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    )


def _calls_a_door(tree: ast.Module) -> bool:
    """Whether the module writes through a shared door, which owns the write on its behalf."""
    return any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in DOORS
        for node in ast.walk(tree)
    )


def _exposes_entry(tree: ast.Module) -> bool:
    """A ``def main`` and the ``main = checker(...)`` binding both make a module runnable."""
    return any(
        isinstance(node, ast.FunctionDef)
        and node.name == ENTRY_POINT
        or isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == ENTRY_POINT for target in node.targets)
        for node in tree.body
    )


def binds_a_document(source: str) -> bool:
    """Whether ``source`` exposes ``main`` and writes a document it owns: a generator."""
    tree = ast.parse(source)
    return _exposes_entry(tree) and (_calls_a_door(tree) or _writes_owned(tree))
