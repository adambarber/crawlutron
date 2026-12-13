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
            and item.value.id in _QUALIFIERS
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
        and annotation.value.id in _QUALIFIERS
    )


def _is_record_name(node: ast.expr) -> bool:
    """A record root by its bare or `typing.`-qualified spelling, so the import spelling
    never decides the verdict.
    """
    if isinstance(node, ast.Name):
        return node.id in _RECORD_ROOTS
    if isinstance(node, ast.Attribute):
        typed = isinstance(node.value, ast.Name) and node.value.id in _QUALIFIERS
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
        if _generic_name(node.value) == "Annotated":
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


_QUALIFIERS = frozenset({"typing", "typing_extensions"})


def _generic_name(node: ast.expr) -> str | None:
    """A generic root's bare or `typing.`-qualified name, so the spelling never decides."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in _QUALIFIERS:
        return node.attr
    return None


def _materialize_tree(node: ast.expr) -> ast.expr:
    """A quoted type is its text at any depth: parse every string constant in a type
    position, and leave values and metadata (`Literal` arguments, an `Annotated` tail) as
    written. An unparseable string is left to the predicates, never a crash.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            return _materialize_tree(ast.parse(node.value, mode="eval").body)
        except SyntaxError:
            return node
    if isinstance(node, ast.Subscript):
        return _materialized_subscript(node)
    if isinstance(node, ast.BinOp):
        left, right = _materialize_tree(node.left), _materialize_tree(node.right)
        if left is node.left and right is node.right:
            return node
        return ast.BinOp(left=left, op=node.op, right=right)
    if isinstance(node, ast.List):
        # A callable's parameter list: `Callable[["dict[str, Any]"], None]`.
        elements = [_materialize_tree(item) for item in node.elts]
        if all(new is old for new, old in zip(elements, node.elts, strict=True)):
            return node
        return ast.List(elts=elements, ctx=ast.Load())
    return node


def _materialized_subscript(node: ast.Subscript) -> ast.Subscript:
    """A subscript's type arguments are types, except a `Literal`'s values and the
    metadata tail `Annotated` carries; a quoted spelling inside them is parsed.
    """
    value = _materialize_tree(node.value)
    generic = _generic_name(node.value)
    elements = list(node.slice.elts) if isinstance(node.slice, ast.Tuple) else [node.slice]
    typed = 1 if generic == "Annotated" else len(elements)
    rebuilt = [
        element if generic == "Literal" or index >= typed else _materialize_tree(element)
        for index, element in enumerate(elements)
    ]
    if value is node.value and all(new is old for new, old in zip(rebuilt, elements, strict=True)):
        return node
    slice_: ast.expr
    if isinstance(node.slice, ast.Tuple):
        slice_ = ast.Tuple(elts=rebuilt, ctx=ast.Load())
    else:
        slice_ = rebuilt[0]
    return ast.Subscript(value=value, slice=slice_, ctx=ast.Load())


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
    checked against, and every value is read by its text before both metrics classify it.
    """
    for node in nodes_of(tree):
        if isinstance(node, ast.TypeAlias):
            yield node.lineno, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if _is_type_alias_annotation(node.annotation):
                yield node.lineno, node.value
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
            and node.value.id in _QUALIFIERS
        ):
            return True
        pending.extend(ast.iter_child_nodes(node))
    return False


def _candidates(tree: ast.AST) -> Iterator[tuple[str, int, str]]:
    for line, alias in _aliases(tree):
        alias = _materialize_tree(alias)
        any_here = _alias_value_mentions_any(alias)
        # An alias declares a type too, so the record budget reads it the same way it
        # reads an annotation -- `type Rows = dict` is a record an author cannot retire.
        record_here = _is_undeclared_record(alias)
        if not (any_here or record_here):
            continue
        source = ast.unparse(alias)
        if any_here:
            yield (ANY, line, source)
        if record_here:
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
            annotation = _materialize_tree(raw)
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
