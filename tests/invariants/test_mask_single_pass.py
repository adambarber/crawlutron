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


class _DeferredPaths:
    """A declared surface that parses the app tree only when a test reads it."""

    def __init__(self, load):
        self._load = load
        self._loaded: tuple[pathlib.Path, ...] | None = None

    def __iter__(self):
        if self._loaded is None:
            self._loaded = tuple(path for path, _ in self._load())
        return iter(self._loaded)


_MESSAGE = "a masking loop rebuilds the line once per match; slice into a list and join once"

#: The masking door the rule governs: the module defining this function, derived by symbol.
_MASKING_SYMBOL = "masked_text"

#: The comprehension forms whose element a literal key picks out unchanged.
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
_Comprehension = ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp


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


def _literal_key(node: ast.expr) -> str | int | None:
    """The literal a subscript reads, or ``None`` when the key is computed."""
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str | int) else None


def _selected_element(node: ast.Subscript) -> ast.expr | None:
    """The expression a literal key selects from a display, or ``None`` when it is opaque.

    A dict hands the value its key carries, a sequence the element its index names (negative
    included), and a comprehension any element, so its generators are what it came from.
    """
    key = _literal_key(node.slice)
    container: ast.expr | None = node.value
    if isinstance(container, ast.Subscript):
        container = _selected_element(container)
    if container is None:
        return None
    if isinstance(container, ast.Dict):
        if not isinstance(key, str):
            return None
        for candidate, value in zip(container.keys, container.values, strict=True):
            if isinstance(candidate, ast.Constant) and candidate.value == key:
                return value
        return None
    if not isinstance(key, int):
        return None
    if isinstance(container, _COMPREHENSIONS):
        return container
    elements = _elements(container)
    return elements[key] if -len(elements) <= key < len(elements) else None


def _comprehension_pairs(target: ast.AST, comprehension: _Comprehension) -> set[tuple[str, str]]:
    """The element a comprehension yields, plus the names each of its generators binds."""
    pairs: set[tuple[str, str]] = set()
    for generator in comprehension.generators:
        pairs |= _alias_pairs(generator.target, generator.iter)
    yielded = comprehension.value if isinstance(comprehension, ast.DictComp) else comprehension.elt
    return pairs | _alias_pairs(target, yielded)


def _alias_pairs(target: ast.AST, value: ast.AST) -> set[tuple[str, str]]:
    """The (bound name, carried name) pairs one target takes from one value, element-wise.

    A name carries through a name, through the element a literal key selects from a display or
    comprehension, and through a one-element display; a call-built value is a boundary.
    """
    target, value = _unstar(target), _unstar(value)
    if isinstance(value, ast.Subscript):
        selected = _selected_element(value)
        return set() if selected is None else _alias_pairs(target, selected)
    if isinstance(value, _COMPREHENSIONS):
        return _comprehension_pairs(target, value)
    if isinstance(target, ast.Name):
        if isinstance(value, ast.Name):
            return {(target.id, value.id)}
        elements = _elements(value)
        return _alias_pairs(target, elements[0]) if len(elements) == 1 else set()
    left, right = _elements(target), _elements(value)
    if len(left) > 1 and len(right) == 1:
        right = _elements(right[0]) or right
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

    A ``with`` item and a ``match`` pattern are the two bindings that are not expression
    pairs, a pattern's names sitting in string fields; an annotation is a type, never a value.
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
    if isinstance(node, ast.With | ast.AsyncWith):
        for item in node.items:
            carried = _context_names(item.context_expr, ast.Load)
            if item.optional_vars is not None:
                for bound in _context_names(item.optional_vars, ast.Store):
                    pairs |= {(bound, name) for name in carried}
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
    """Whether ``node`` joins strings, so the value a statement writes is rebuilt from them.

    An arithmetic ``+`` on a counter (``count = count + 1``) reads the same way, so it reds:
    the rule errs toward loud, and ``arithmetic-counter-rebind`` pins that boundary.
    """
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.Mult):
        return True
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add | ast.Mult):
        return True
    func = node.func if isinstance(node, ast.Call) else None
    return isinstance(func, ast.Attribute) and func.attr in {"join", "format"}


def _assembles_string(node: ast.AST) -> bool:
    """Whether an augmented value assembles a string along its arithmetic spine.

    A slice, a literal or a joined form is evidence; a keyed subscript or a call interior
    is a measured quiet boundary.
    """
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Slice)
    if isinstance(node, ast.BinOp):
        return _assembles_string(node.left) or _assembles_string(node.right)
    return False


def _write_reads(statement: ast.AST) -> Iterator[tuple[str, set[str]]]:
    """Each name ``statement`` writes, paired with the names its concatenation consumes.

    A concatenating form consumes the carried string — an augmented string assembly also
    reads its own ``Store`` target — while a call or dict rebind copies nothing.
    """
    rebuilt = {
        name
        for node in local_nodes(statement)
        if _concatenating(node)
        for name in _context_names(node, ast.Load)
    }
    if isinstance(statement, ast.AugAssign) and isinstance(statement.op, ast.Add | ast.Mult):
        if _assembles_string(statement.value):
            rebuilt |= set(_context_names(statement.target, ast.Store))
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

    Descends the whole loop body, so a recopy inside a case, with or nested loop is found
    at any depth; a while condition runs per iteration, so a walrus there writes too.
    """
    edges = _alias_edges(scope)
    found: set[tuple[int, str]] = set()
    for loop in (node for node in local_nodes(scope) if isinstance(node, _LOOPS)):
        carried = _carried_before(scope, loop)
        writes = [
            (statement.lineno, target, reads)
            for statement in local_nodes(loop)
            if isinstance(statement, ast.stmt) and statement is not loop
            for target, reads in _write_reads(statement)
        ]
        if isinstance(loop, ast.While):
            writes += [(loop.lineno, target, reads) for target, reads in _write_reads(loop.test)]
        for line, target, reads in writes:
            if target in carried and reads & _aliases(edges, target):
                found.add((line, target))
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
_MASKING_SURFACE = _DeferredPaths(_masking_trees)


def _bites() -> Sequence[Bites]:
    """One proof per corpus row the rule must go red on, boundaries excluded."""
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
        "line's length. Follow each bind through every store/load pair the AST shows, header "
        "targets, loop conditions and augmented string assemblies included; a value passed "
        "through a call is out of reach, and an arithmetic `+` on a counter reds in the loud "
        "direction."
    ),
    premise=None,
    bite=_bites,
    clean=_clean,
    scope=_masking_trees,
    surface=_MASKING_SURFACE,
)

RULES = Registry((NO_PER_MATCH_REBUILD,))
test_rules_clean, test_rules_bite = RULES.as_tests()


@pytest.mark.parametrize("row", shape_rows(), ids=lambda row: row.shape)
def test_every_binding_form_is_followed_or_declared_a_boundary(row: ShapeRow) -> None:
    """A rename launders nothing the AST can see; every other row is a measured boundary."""
    assert tuple(offending_lines(row.source)) == row.expected
