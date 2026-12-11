"""The member surface a double and its real class are read on.

Two readers over one word "member": the static AST read of a class body, and
the MRO-wide static read of a runtime class that no instance can be built for.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from collections.abc import Iterable, Iterator


def class_members(node: ast.ClassDef) -> frozenset[str]:
    """One class body's public members: annotations, defs, and ``self.X`` targets.

    Every method body counts, nested scopes excluded; ``setattr`` and other
    dynamic writes are invisible to a static read.
    """
    names: set[str] = set()
    for stmt in node.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not stmt.name.startswith("_"):
                names.add(stmt.name)
            names.update(_self_attributes(stmt))
        elif isinstance(stmt, ast.Assign):
            names.update(_target_names(stmt.targets, names=True))
        elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
            names.update(_target_names([stmt.target], names=True))
    return frozenset(names)


def _target_names(targets: Iterable[ast.expr], *, names: bool) -> Iterator[str]:
    """Public names assignment targets bind: ``self.X`` always, plain names if asked."""
    for target in targets:
        if isinstance(target, ast.Name):
            if names and not target.id.startswith("_"):
                yield target.id
        elif isinstance(target, ast.Attribute):
            if isinstance(target.value, ast.Name) and target.value.id == "self":
                if not target.attr.startswith("_"):
                    yield target.attr
        elif isinstance(target, (ast.Tuple, ast.List)):
            yield from _target_names(target.elts, names=names)
        elif isinstance(target, ast.Starred):
            yield from _target_names([target.value], names=names)


def _self_attributes(node: ast.AST) -> Iterator[str]:
    """The public ``self.X`` names one statement establishes, nested scopes pruned."""
    for inner in _own_scope(node):
        if isinstance(inner, ast.Assign):
            yield from _target_names(inner.targets, names=False)
        elif isinstance(inner, (ast.AnnAssign, ast.AugAssign)):
            yield from _target_names([inner.target], names=False)


def _own_scope(node: ast.AST) -> Iterator[ast.AST]:
    """Every descendant of `node` in its own frame: functions, lambdas and classes pruned."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        yield child
        yield from _own_scope(child)


def class_table(source: str) -> dict[str, ast.ClassDef]:
    """Every top-level class in one module source, by name."""
    return {node.name: node for node in ast.parse(source).body if isinstance(node, ast.ClassDef)}


def standin_members(source: str, fake: str) -> frozenset[str]:
    """The members `fake` carries, including everything it inherits in that module."""
    classes = class_table(source)
    members: set[str] = set()
    stack = [classes[fake]]
    while stack:
        node = stack.pop()
        members |= class_members(node)
        for base in node.bases:
            if isinstance(base, ast.Name) and base.id in classes:
                stack.append(classes[base.id])
    return frozenset(members)


def _static_self_members(cls: type) -> frozenset[str]:
    """One class body's public ``self.X`` targets: assignments, annotations, augments.

    An unreadable source is a loud skip -- the class contributes nothing and the
    row stays honestly unprovable -- never a silent empty surface for the WHOLE row.
    """
    try:
        source = textwrap.dedent(inspect.getsource(cls))
    except (OSError, TypeError):
        return frozenset()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ClassDef) and node.name == cls.__name__:
            return class_members(node)
    return frozenset()


def mro_static_members(real: type) -> frozenset[str]:
    """Public ``self.X`` names `real` sets, read across its whole MRO statically.

    Covers instance state ``dir(Cls)`` cannot see; unreadable bases are skipped
    and a ``setattr`` write stays invisible, so an undeclared row is unprovable.
    """
    members: set[str] = set()
    for cls in real.__mro__:
        members |= _static_self_members(cls)
    return frozenset(members)
