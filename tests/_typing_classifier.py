"""The annotation classifier: which annotations carry an undeclared record or an ``Any``.

Split out of the ratchet so the gate stays under the file ceiling; the gate owns the budgets,
this module owns the reading (one place where "counted" is decided, one place to mutate).
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass

from tests.chokepoint_walks import nodes_of

METRIC = "undeclared record"
ANY = "annotated Any"

# The record metric counts undeclared records; the Any metric is the running program (#2222),
# its budgets are the measured live counts and move down only.
_RECORD_ROOTS = frozenset(
    {"dict", "Dict", "list", "List", "tuple", "Tuple", "Mapping", "MutableMapping", "Sequence"}
)

#: A type alias's value is one of these node kinds: a name, a subscript, a qualified name or a
#: union. A display, a call or a literal is a value binding, never a declared type.
_TYPE_EXPRESSIONS = (ast.Name, ast.Subscript, ast.Attribute, ast.BinOp)


@dataclass(frozen=True)
class Offender:
    where: str
    annotation: str

    def __str__(self) -> str:
        return f"{self.where} -> {self.annotation}"


def _mentions_any(node: ast.AST) -> bool:
    """Any ``Any`` inside this annotation: a bare name, or ``typing.Any`` itself. An
    unrelated attribute spelled ``Any`` belongs to another namespace and is not this type.
    """
    return any(
        (isinstance(item, ast.Name) and item.id == "Any")
        or (
            isinstance(item, ast.Attribute)
            and item.attr == "Any"
            and isinstance(item.value, ast.Name)
            and item.value.id == "typing"
        )
        for item in nodes_of(node)
    )


def _is_type_alias_annotation(annotation: ast.expr) -> bool:
    """``X: TypeAlias = ...`` -- the pre-695 spelling of a declared type alias."""
    if isinstance(annotation, ast.Name):
        return annotation.id == "TypeAlias"
    return (
        isinstance(annotation, ast.Attribute)
        and annotation.attr == "TypeAlias"
        and isinstance(annotation.value, ast.Name)
        and annotation.value.id == "typing"
    )


def _is_record_name(node: ast.expr) -> bool:
    """A record root by its bare or `typing.`-qualified spelling, so the import spelling
    never decides the verdict.
    """
    if isinstance(node, ast.Name):
        return node.id in _RECORD_ROOTS
    if isinstance(node, ast.Attribute):
        typed = isinstance(node.value, ast.Name) and node.value.id == "typing"
        return typed and node.attr in _RECORD_ROOTS
    return False


def _record_node(node: ast.expr) -> ast.expr | None:
    """The node that WRITES the record this position declares. ``Annotated`` is metadata
    around the type a caller is checked against, so it is descended; a union yields the
    record side; a subscript names its record in ``value``. None means not a record.
    """
    if isinstance(node, ast.BinOp):  # `X | Y`
        return _record_node(node.left) or _record_node(node.right)
    if isinstance(node, ast.Subscript):
        if isinstance(node.value, ast.Name) and node.value.id == "Annotated":
            inner = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            return _record_node(inner[0]) if inner else None
        return node if _is_record_name(node.value) else None
    return node if _is_record_name(node) else None


def _is_undeclared_record(node: ast.expr) -> bool:
    """A record whose key set nobody wrote down: bare (`dict`), or carrying ``Any`` inside
    a subscript (`dict[str, Any]`). A subscript with concrete arguments is a declaration.
    """
    root = _record_node(node)
    return root is not None and (not isinstance(root, ast.Subscript) or _mentions_any(node))


def _materialized(annotation: ast.expr) -> ast.expr:
    """A quoted annotation (`x: "dict[str, Any]"`) is a type too: parse its text, and
    leave an unparseable one to the predicates rather than guessing.
    """
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        try:
            return ast.parse(annotation.value, mode="eval").body
        except SyntaxError:
            return annotation
    return annotation


def _is_type_expression(value: ast.expr) -> bool:
    """Whether an assignment's value is a type expression -- never a display, a call, or a
    literal, so `DEFAULTS = {"k": Any}` stays quiet while `Rows = dict[str, Any]` counts.
    """
    if isinstance(value, ast.Constant):
        return value.value is None
    return isinstance(value, _TYPE_EXPRESSIONS)


def candidates(tree: ast.AST) -> list[tuple[str, int, str]]:
    """Every (metric, lineno, annotation) this tree offers, counted or not. Four type
    positions carry what a caller is checked against: an argument, an annotated assignment
    (also a dataclass field), a return, and a type-alias value.
    """
    return list(_candidates(tree))


def _aliases(tree: ast.AST) -> Iterator[tuple[int, ast.expr]]:
    """Every declared type alias's value: PEP 695 ``type X = ...``, ``X = <type expression>``,
    ``A = B = ...``, and the pre-695 ``X: TypeAlias = ...``; each declares a type a caller is
    checked against, and each is classified for both metrics.
    """
    for node in nodes_of(tree):
        if isinstance(node, ast.TypeAlias):
            yield node.lineno, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if _is_type_alias_annotation(node.annotation):
                yield node.lineno, _materialized(node.value)
        elif isinstance(node, ast.Assign):
            named = all(isinstance(target, ast.Name) for target in node.targets)
            if named and _is_type_expression(node.value):
                yield node.lineno, node.value


def _alias_value_mentions_any(value: ast.expr) -> bool:
    """An alias value's ``Any``, skipping call subtrees: `Annotated[dict[str, Any], Field(...)]`
    is a type a caller is checked against, while `cast(Any, self).value` is a computed value.
    """
    pending: list[ast.AST] = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Call):
            continue
        if (isinstance(node, ast.Name) and node.id == "Any") or (
            isinstance(node, ast.Attribute)
            and node.attr == "Any"
            and isinstance(node.value, ast.Name)
            and node.value.id == "typing"
        ):
            return True
        pending.extend(ast.iter_child_nodes(node))
    return False


def _candidates(tree: ast.AST) -> Iterator[tuple[str, int, str]]:
    for line, alias in _aliases(tree):
        source = ast.unparse(alias)
        if _alias_value_mentions_any(alias):
            yield (ANY, line, source)
        # An alias declares a type too, so the record budget reads it the same way it
        # reads an annotation -- `type Rows = dict` is a record an author cannot retire.
        if _is_undeclared_record(alias):
            yield (METRIC, line, source)
    for node in nodes_of(tree):
        lineno = getattr(node, "lineno", None)
        if lineno is None:
            continue
        annotations: list[ast.expr] = []
        if isinstance(node, ast.arg):
            arg_annotation: ast.expr | None = node.annotation
            if arg_annotation is not None:
                annotations.append(arg_annotation)
        elif isinstance(node, ast.AnnAssign):
            annotations.append(node.annotation)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns is not None:
            annotations.append(node.returns)
        for raw in annotations:
            annotation = _materialized(raw)
            # Every Any in the annotation counts: a spine Any is the same
            # unverified claim as a bare one, one layer in (#2222).
            any_here = _mentions_any(annotation)
            record_here = _is_undeclared_record(annotation)
            if not (any_here or record_here):
                continue
            source = ast.unparse(annotation)
            if any_here:
                yield (ANY, lineno, source)
            if record_here:
                yield (METRIC, lineno, source)
