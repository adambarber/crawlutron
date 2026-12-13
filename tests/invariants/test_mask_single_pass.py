"""The masking loop must be one forward pass: no statement may rebuild the line it masks.

Per-match concatenation copies the whole string once per credential, so a hostile service makes
the cost quadratic; the relation is derived from AST store/load child pairs, never a statement list.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Iterator, Sequence

import pytest

from tests._walk_readers import local_nodes
from tests.chokepoint_walks import app_trees
from tests.invariants._mask_corpus import (
    ONE_PASS_EMIT,
    QUIET_COUNTERS,
    ShapeRow,
    shape_rows,
)
from tests.rules import Bites, Registry, Rule

_MESSAGE = "a masking loop rebuilds the line once per match; slice into a list and join once"

#: The masking door the rule governs: the module defining this function, derived by symbol.
_MASKING_SYMBOL = "masked_text"

#: The scopes an alias relation is computed within: a module, or one function's body.
_SCOPES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)

#: The loop forms whose body runs once per match.
_LOOPS = (ast.For, ast.AsyncFor, ast.While)


def _elements(node: ast.AST) -> list[ast.expr]:
    """The element expressions of a tuple or list display, or nothing."""
    return list(node.elts) if isinstance(node, ast.Tuple | ast.List) else []


def _unstar(node: ast.AST) -> ast.AST:
    """A starred target or value stripped to the expression it carries."""
    return node.value if isinstance(node, ast.Starred) else node


def _alias_pairs(target: ast.AST, value: ast.expr) -> set[tuple[str, str]]:
    """The (bound name, carried name) pairs one target binds, element-wise through a tuple.

    Only a name-for-name move pairs: ``prev = out``, ``*prev, = (out,)``, ``prev, _ = out, 0``.
    A value built by a call, a subscript or a container is a boundary, not an alias.
    """
    stripped_target, stripped_value = _unstar(target), _unstar(value)
    if isinstance(stripped_target, ast.Name):
        if isinstance(stripped_value, ast.Name):
            return {(stripped_target.id, stripped_value.id)}
        single = _elements(stripped_value)
        return _alias_pairs(stripped_target, single[0]) if len(single) == 1 else set()
    left, right = _elements(stripped_target), _elements(stripped_value)
    if not left or len(left) != len(right):
        return set()
    pairs: set[tuple[str, str]] = set()
    for target_item, value_item in zip(left, right, strict=False):
        pairs |= _alias_pairs(target_item, value_item)
    return pairs


def _pattern_names(pattern: ast.AST) -> set[str]:
    """Every name a match pattern binds, including a rest name and a class keyword."""
    found: set[str] = set()
    for node in ast.walk(pattern):
        for field in ("name", "rest"):
            bound = getattr(node, field, None)
            if isinstance(bound, str):
                found.add(bound)
    return found


def _context_names(node: ast.AST, context: type[ast.expr_context]) -> set[str]:
    """Every name ``node`` reads or stores, skipping a comprehension's own scope."""
    found: set[str] = set()
    stack: list[ast.AST] = [node]
    while stack:
        current = stack.pop()
        if current is not node and isinstance(
            current, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
        ):
            continue
        if isinstance(current, ast.Name) and isinstance(current.ctx, context):
            found.add(current.id)
        stack.extend(ast.iter_child_nodes(current))
    return found


def _node_pairs(node: ast.AST) -> set[tuple[str, str]]:
    """The alias pairs one node makes, read off its own store and load child expressions.

    Two bindings sit in a string field and are read explicitly: ``except E as name``, and a
    ``match`` case pattern's names. An annotation is a type, never a value.
    """
    annotation = node.annotation if isinstance(node, ast.AnnAssign) else None
    children = [
        child
        for child in ast.iter_child_nodes(node)
        if isinstance(child, ast.expr) and child is not annotation
    ]
    targets = [child for child in children if isinstance(getattr(child, "ctx", None), ast.Store)]
    sources = [child for child in children if isinstance(getattr(child, "ctx", None), ast.Load)]
    pairs: set[tuple[str, str]] = set()
    if targets and sources and not isinstance(node, ast.AugAssign):
        for target in targets:
            pairs |= _alias_pairs(target, sources[0])
    if isinstance(node, ast.ExceptHandler) and node.name and node.type is not None:
        pairs |= {(node.name, name) for name in _context_names(node.type, ast.Load)}
    if isinstance(node, ast.Match):
        carried = _context_names(node.subject, ast.Load)
        for case in node.cases:
            pairs |= {(bound, name) for bound in _pattern_names(case.pattern) for name in carried}
    return pairs


def _alias_edges(scope: ast.AST) -> dict[str, set[str]]:
    """Names interchangeable with this one, both ways: one string under two names."""
    edges: dict[str, set[str]] = {}
    for node in local_nodes(scope):
        for bound, carried in _node_pairs(node):
            edges.setdefault(bound, set()).add(carried)
            edges.setdefault(carried, set()).add(bound)
    return edges


def _aliases(edges: dict[str, set[str]], name: str) -> set[str]:
    """Every name that may hold the same string as ``name``, transitively."""
    seen = {name}
    pending = [name]
    while pending:
        for other in edges.get(pending.pop(), ()):
            if other not in seen:
                seen.add(other)
                pending.append(other)
    return seen


def _concatenating(node: ast.AST) -> bool:
    """Whether ``node`` joins strings, so the value a statement writes is rebuilt from them."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.Mult):
        return True
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add | ast.Mult):
        return True
    func = node.func if isinstance(node, ast.Call) else None
    return isinstance(func, ast.Attribute) and func.attr in {"join", "format"}


def _write_reads(statement: ast.stmt) -> Iterator[tuple[str, set[str]]]:
    """Each name ``statement`` writes, paired with the names its concatenation consumes.

    Only a concatenating form consumes the carried string: a self-referential rebind through
    a call or a dict unpack (``node = node.get(part)``) reads the name but copies nothing.
    """
    rebuilt = {
        name
        for node in local_nodes(statement)
        if _concatenating(node)
        for name in _context_names(node, ast.Load)
    }
    for child in ast.iter_child_nodes(statement):
        if isinstance(child, ast.expr):
            for name in _context_names(child, ast.Store):
                yield name, rebuilt


def _carried_before(scope: ast.AST, loop: ast.stmt) -> set[str]:
    """Names the scope already held when ``loop`` began: the accumulator is one of these."""
    return {
        name
        for node in local_nodes(scope)
        if isinstance(node, ast.stmt) and node.lineno < loop.lineno
        for child in ast.iter_child_nodes(node)
        if isinstance(child, ast.expr)
        for name in _context_names(child, ast.Store)
    }


def _loop_offences(scope: ast.AST) -> list[tuple[int, str]]:
    """Every statement inside a loop that reads a name holding the string it writes.

    Descends the whole loop body rather than its direct statements, so a recopy inside a
    ``case``, ``with`` or nested loop is found at whatever depth it sits.
    """
    edges = _alias_edges(scope)
    found: set[tuple[int, str]] = set()
    for loop in (node for node in local_nodes(scope) if isinstance(node, _LOOPS)):
        carried = _carried_before(scope, loop)
        for statement in local_nodes(loop):
            if not isinstance(statement, ast.stmt) or statement is loop:
                continue
            for target, reads in _write_reads(statement):
                if target in carried and reads & _aliases(edges, target):
                    found.add((statement.lineno, target))
    return sorted(found)


def _scopes_in(tree: ast.Module) -> list[ast.AST]:
    """Every scope the alias relation is computed within: the module and each function.

    ``local_nodes`` stops at a def, so a module-scope-only walk sees no loop body at all and
    would report nothing for a file whose loops all live inside functions.
    """
    return [node for node in ast.walk(tree) if isinstance(node, _SCOPES)]


def _offences_in(tree: ast.Module) -> list[tuple[int, str]]:
    """Every offence across every scope of one module, deduplicated by line and name."""
    return sorted({offence for scope in _scopes_in(tree) for offence in _loop_offences(scope)})


def offending_lines(source: str) -> list[int]:
    """The distinct line numbers in ``source`` where a masking loop recopies its own line."""
    return sorted({line for line, _ in _offences_in(ast.parse(source))})


def _rebuild_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    return [f"{path}:{line} {_MESSAGE}" for line, _ in _offences_in(tree)]


def _masking_trees(*, exclude: frozenset[str] = frozenset()) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """The trees defining the masking door: a loop inside one must emit in a single pass.

    A masking modality rebuilds the masked line, so only the module that owns masking is governed;
    an unrelated loop that trims a value by slicing it is no per-credential copy.
    """
    return tuple(
        (path, tree)
        for path, tree in app_trees(exclude=exclude)
        if any(isinstance(node, ast.FunctionDef) and node.name == _MASKING_SYMBOL for node in tree.body)
    )


#: The surface this rule claims: every tree defining the masking door, derived, never typed.
_MASKING_SURFACE: tuple[pathlib.Path, ...] = tuple(path for path, _ in _masking_trees())


def _bites() -> Sequence[Bites]:
    """One proof per binding derivation the corpus expects a recopy on."""
    return tuple(
        Bites(source=row.source, marker=_MESSAGE, count=len(row.expected))
        for row in shape_rows()
        if row.expected
    )


def _clean() -> Sequence[str]:
    """Every measured boundary, plus the sanctioned emitter and a counter that is no alias."""
    return (*(row.source for row in shape_rows() if not row.expected), ONE_PASS_EMIT, QUIET_COUNTERS)


NO_PER_MATCH_REBUILD = Rule(
    name="masking-loop-never-rebuilds-the-line-per-match",
    find=_rebuild_offenders,
    summary=(
        "A masking loop that rebuilds the string once per credential is quadratic in a hostile "
        "line's length. Follow each bind through every store/load pair the AST shows; a value "
        "passed through a call, a subscript or a container is out of syntactic reach."
    ),
    premise=None,
    bite=_bites,
    clean=_clean,
    scope=_masking_trees,
    surface=_MASKING_SURFACE,
)

RULES = Registry((NO_PER_MATCH_REBUILD,))


@pytest.mark.parametrize("row", shape_rows(), ids=lambda row: row.shape)
def test_every_binding_form_is_followed_or_declared_a_boundary(row: ShapeRow) -> None:
    """A rename launders nothing the AST can see; every other row is a measured boundary."""
    assert tuple(offending_lines(row.source)) == row.expected


def test_the_rule_rejects_every_derivation_and_spares_every_boundary() -> None:
    """The same corpus, driven through the rule: its proofs fire and its lookalikes stay quiet."""
    RULES.check_all_bite()


def test_no_rule_violations() -> None:
    RULES.check_all_clean()
