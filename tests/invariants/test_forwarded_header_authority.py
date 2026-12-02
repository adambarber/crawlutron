"""Forwarded-header authority (#741): one derivation door, no second trust edge.

The anonymous meter trusts ``X-Forwarded-For`` only through ``forwarded_peer``;
a read of any forwarded header elsewhere in the app trees is an unaudited trust edge.
"""

from __future__ import annotations

import ast
import pathlib

from tests._walk_primitives import parent_map
from tests._walk_trees import app_trees
from tests.invariants._shared import _relative_app_path

_DOOR_FILE = "packages/rest/src/crawlutron_rest/api/client_identity.py"
_DOOR_FUNCTION = "forwarded_peer"
_FORWARDED = frozenset({"forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip"})
_LOOKUP_ATTRS = frozenset({"get", "getheader", "getlist"})
_NORMALISERS = frozenset({"lower", "casefold", "strip"})
Read = tuple[str, str | None, int]
Literals = dict[str, str]
Index = dict[str, Literals]


def _constant_text(node: ast.AST) -> str | None:
    """The text of a literal key: a string, a no-placeholder f-string, or a ``+`` join of both."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = [
            part for part in node.values if isinstance(part, ast.Constant) and isinstance(part.value, str)
        ]
        if len(parts) == len(node.values):
            return "".join(str(part.value) for part in parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _constant_text(node.left)
        right = _constant_text(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _module_literals(tree: ast.Module) -> Literals:
    """Every ``name = "literal"`` binding in the module, so a computed key still resolves."""
    bound: Literals = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            value = _constant_text(node.value)
            if value is not None:
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        bound.setdefault(target.id, value)
    return bound


def _imported_literals(tree: ast.Module, index: Index) -> Literals:
    """Forwarded constants imported by name from another app module, resolved via ``index``."""
    bound: Literals = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            exported = index.get(node.module, {})
            for alias in node.names:
                value = exported.get(alias.name)
                if value is not None:
                    bound[alias.asname or alias.name] = value
    return bound


def _name_value(node: ast.AST, literals: Literals) -> str | None:
    """The lowercased header name ``node`` denotes, through case normalisers and constants."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _NORMALISERS
        and not node.args
    ):
        return _name_value(node.func.value, literals)
    text = _constant_text(node)
    if text is not None:
        return text.lower()
    if isinstance(node, ast.Name):
        value = literals.get(node.id)
        return value.lower() if value is not None else None
    return None


def _forwarded_key(node: ast.AST, literals: Literals) -> str | None:
    """The forwarded-header name ``node`` reads, or None when it reads no such header.

    Covers lookup calls, subscripts, and name comparisons (``in``/``==``); a key
    computed from literals or module/imported constants resolves, a runtime one does not.
    """
    operands: list[ast.AST] = []
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr in _LOOKUP_ATTRS and node.args:
            operands = [node.args[0]]
    elif isinstance(node, ast.Subscript):
        operands = [node.slice]
    elif isinstance(node, ast.Compare):
        operands = [node.left, *node.comparators]
    return next(
        (value for value in (_name_value(operand, literals) for operand in operands) if value in _FORWARDED),
        None,
    )


def _enclosing_function(parents: dict[int, ast.AST], node: ast.AST) -> str | None:
    """The name of the function ``node`` sits in, or None at module scope."""
    current: ast.AST = node
    while id(current) in parents:
        current = parents[id(current)]
        if isinstance(current, ast.FunctionDef | ast.AsyncFunctionDef):
            return current.name
    return None


def _forwarded_reads(tree: ast.Module, index: Index | None = None) -> list[tuple[str | None, int]]:
    """Every forwarded-header read in ``tree`` as ``(enclosing function, line)``."""
    parents = parent_map(tree)
    literals = _module_literals(tree)
    if index is not None:
        literals = {**_imported_literals(tree, index), **literals}
    return [
        (_enclosing_function(parents, node), node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.expr) and _forwarded_key(node, literals) is not None
    ]


def _module_name(path: pathlib.Path) -> str:
    """The dotted module name of an app file, derived from its ``src``-relative path."""
    parts = path.with_suffix("").parts
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    return ".".join(parts)


def _reads_across_app_trees() -> list[Read]:
    """Every forwarded-header read in the app trees, with its file path."""
    trees = app_trees()
    index = {_module_name(path): _module_literals(tree) for path, tree in trees}
    return [
        (_relative_app_path(path), owner, line)
        for path, tree in trees
        for owner, line in _forwarded_reads(tree, index)
    ]


def test_every_forwarded_header_read_is_the_one_derivation_door():
    """No module reads a forwarded header outside ``forwarded_peer``; the door reads exactly one."""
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


def test_every_lookup_shape_is_detected():
    """Each lookup shape a second trust edge could take is a reported read."""
    shapes = {
        "get": "request.headers.get('x-real-ip')",
        "getheader": "request.headers.getheader('forwarded')",
        "getlist": "request.headers.getlist('x-forwarded-for')",
        "subscript": "request.headers['x-forwarded-for']",
        "membership": "'x-forwarded-for' in request.headers",
        "normalised": "request.headers.get('X-Forwarded-Host'.lower())",
    }
    for label, source in shapes.items():
        assert _forwarded_reads(ast.parse(source)) == [(None, 1)], f"{label} missed"


def test_a_name_comparison_inside_an_items_loop_is_detected():
    """Iterating headers and matching the name compares it, which is still a read."""
    source = (
        "def sneaky(request):\n"
        "    for name, value in request.headers.items():\n"
        "        if name.lower() == 'x-forwarded-for':\n"
        "            return value\n"
    )
    assert _forwarded_reads(ast.parse(source)) == [("sneaky", 3)]


def test_a_key_computed_from_literals_is_detected():
    """A key assembled in the module or in the function still resolves to the header name."""
    module_level = "KEY = 'x-forwarded' + '-for'\ndef sneaky(request):\n    return request.headers.get(KEY)\n"
    assert _forwarded_reads(ast.parse(module_level)) == [("sneaky", 3)]
    local = (
        "def sneaky(request):\n"
        "    header = f'x-real-{suffix}'\n"
        "    header = 'x-real-ip'\n"
        "    return request.headers.get(header)\n"
    )
    assert _forwarded_reads(ast.parse(local)) == [("sneaky", 4)]


def test_an_imported_constant_key_is_detected():
    """A header name imported from another app module resolves through the constant index."""
    index = {"gateway.headers": {"FORWARDED_KEY": "x-forwarded-for"}}
    source = (
        "from gateway.headers import FORWARDED_KEY\n"
        "def sneaky(request):\n"
        "    return request.headers.get(FORWARDED_KEY)\n"
    )
    assert _forwarded_reads(ast.parse(source), index) == [("sneaky", 3)]


def test_enumeration_and_declaration_are_not_reads():
    """Enumerating every header, or declaring the name in a refusal set, is not a trust edge."""
    source = (
        "REFUSED = frozenset({'x-forwarded-for'})\n"
        "def sweep(request):\n"
        "    return [name for name in request.headers.keys()]\n"
    )
    assert _forwarded_reads(ast.parse(source)) == []
