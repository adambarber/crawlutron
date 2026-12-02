"""Forwarded-header authority (#741): one derivation door, no second trust edge.

The anonymous meter trusts ``X-Forwarded-For`` only through ``_forwarded_peer``; a read
of any forwarded header anywhere else in the app trees is an unaudited trust edge.
"""

from __future__ import annotations

import ast

from tests._walk_primitives import parent_map
from tests._walk_trees import app_trees
from tests.invariants._shared import _relative_app_path

_DOOR_FILE = "packages/rest/src/crawlutron_rest/api/client_identity.py"
_DOOR_FUNCTION = "forwarded_peer"
_FORWARDED = frozenset({"forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip"})
_LOOKUP_ATTRS = frozenset({"get", "getheader"})
Read = tuple[str, str | None, int]


def _module_literals(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = "literal"`` bindings, so a constant header key still resolves."""
    bound: dict[str, str] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    bound[target.id] = node.value.value
    return bound


def _forwarded_key(node: ast.AST, literals: dict[str, str]) -> str | None:
    """The forwarded-header name ``node`` reads, or None when it reads no such header."""
    key: ast.AST | None = None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
        key = node.args[0] if node.func.attr in _LOOKUP_ATTRS else None
    elif isinstance(node, ast.Subscript):
        key = node.slice
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        value = key.value.lower()
    elif isinstance(key, ast.Name):
        value = literals.get(key.id, "").lower()
    else:
        return None
    return value if value in _FORWARDED else None


def _enclosing_function(parents: dict[int, ast.AST], node: ast.AST) -> str | None:
    """The name of the function ``node`` sits in, or None at module scope."""
    current: ast.AST = node
    while id(current) in parents:
        current = parents[id(current)]
        if isinstance(current, ast.FunctionDef | ast.AsyncFunctionDef):
            return current.name
    return None


def _forwarded_reads(tree: ast.Module) -> list[tuple[str | None, int]]:
    """Every forwarded-header read in ``tree`` as ``(enclosing function, line)``."""
    parents = parent_map(tree)
    literals = _module_literals(tree)
    return [
        (_enclosing_function(parents, node), node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.expr) and _forwarded_key(node, literals) is not None
    ]


def _reads_across_app_trees() -> list[Read]:
    """Every forwarded-header read in the app trees, with its file path."""
    return [
        (_relative_app_path(path), owner, line)
        for path, tree in app_trees()
        for owner, line in _forwarded_reads(tree)
    ]


def test_every_forwarded_header_read_is_the_one_derivation_door():
    """No module reads a forwarded header outside ``_forwarded_peer``; the door reads exactly one."""
    reads = _reads_across_app_trees()
    assert reads, "no forwarded-header read found: the derivation door vanished or the walk broke"
    offenders = [read for read in reads if read[0] != _DOOR_FILE or read[1] != _DOOR_FUNCTION]
    assert not offenders, f"a forwarded header is read outside {_DOOR_FILE}:{_DOOR_FUNCTION}: {offenders}"
    assert len(reads) == 1, f"the door reads {len(reads) - 1} extra forwarded header(s): {reads}"


def test_a_bypass_read_is_reported_from_any_module():
    """A decoy trust edge is an offender wherever it lives, constant key or not."""
    source = (
        "HEADER = 'x-real-ip'\n"
        "def sneaky(request):\n"
        "    return request.headers.get(HEADER) or request.headers['x-forwarded-for']\n"
    )
    reads = _forwarded_reads(ast.parse(source))
    assert reads == [("sneaky", 3), ("sneaky", 3)], reads
