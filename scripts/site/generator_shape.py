"""A module binds its document the way every generator here does; this parses that claim."""

from __future__ import annotations

import ast

#: The names a generator binds to the document it owns; both spellings are in live use.
DOCUMENT_NAMES = frozenset({"DOC", "DOCUMENT"})
#: The entry point a generator exposes; ``checker(...)`` binds it, so an assignment counts.
ENTRY_POINT = "main"


def _names_a_target(node: ast.stmt) -> bool:
    """Whether a statement binds a document constant to a value it actually holds."""
    if isinstance(node, ast.Assign):
        named = [target.id for target in node.targets if isinstance(target, ast.Name)]
        return bool(set(named) & DOCUMENT_NAMES) and not _is_empty(node.value)
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return node.target.id in DOCUMENT_NAMES
    return isinstance(node, ast.ImportFrom) and any(alias.asname in DOCUMENT_NAMES for alias in node.names)


def _is_empty(value: ast.expr) -> bool:
    """An empty literal is a compute-only module's placeholder, not a document of its own."""
    return isinstance(value, ast.Constant) and not value.value


def _exposes_entry(node: ast.stmt) -> bool:
    """A ``def main`` and the ``main = checker(...)`` binding both make a module runnable."""
    if isinstance(node, ast.FunctionDef):
        return node.name == ENTRY_POINT
    if isinstance(node, ast.Assign):
        return any(isinstance(target, ast.Name) and target.id == ENTRY_POINT for target in node.targets)
    return False


def binds_a_document(source: str) -> bool:
    """Whether ``source`` binds a module document constant and exposes ``main``: a generator."""
    tree = ast.parse(source)
    return any(_names_a_target(node) for node in tree.body) and any(
        _exposes_entry(node) for node in tree.body
    )
