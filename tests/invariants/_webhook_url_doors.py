"""Where a webhook credential can escape: the AST machinery behind the door rule.

Only the resolver lives here; the sanctioned-site policy is passed in by the rule,
so the rule file stays readable and both files stay under the size ceiling.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Collection

from tests.chokepoint_paths import relative_posix
from tests.chokepoint_walks import (
    enclosing_function,
    nodes_of,
    offender_at,
    parent_map,
    resolved_expr_name,
)

#: Names whose ``.raw`` IS the webhook credential: the admitted target under every
#: spelling (``target``, ``self._target``, ``payload["target"]``), and its type.
_RAW_TARGET_HOLDERS = frozenset({"WebhookTarget", "target", "_target"})

#: Wrappers whose result is still the masked value: ``redact_url(str(x.raw))``.
_TRANSPARENT_WRAPPERS = frozenset({"str"})


def _holder_name(tree: ast.AST, expr: ast.expr) -> str:
    """The terminal holder an attribute chain or string subscript ends at.

    ``self._target`` -> ``_target``; ``payload["target"]`` -> ``target``; a
    computed subscript resolves to nothing, so ``<NormalizedUrl>.raw`` stays quiet.
    """
    if isinstance(expr, ast.Subscript):
        key = expr.slice
        return key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else ""
    return resolved_expr_name(tree, expr).rsplit(".", 1)[-1]


def _is_redaction_call(call: ast.Call) -> bool:
    """True for a call to the one redaction mechanism."""
    return ast.unparse(call.func).rsplit(".", 1)[-1] == "redact_url"


def _feeds_the_redaction_chokepoint(node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    """True when the raw read is an argument to a redaction call.

    Positional, ``url=`` keyword and one ``str()`` wrap all never emit the raw form.
    """
    current: ast.AST = node
    while True:
        owner = parents.get(id(current))
        if isinstance(owner, ast.keyword) and owner.value is current:
            current = owner
            continue
        if not isinstance(owner, ast.Call):
            return False
        if any(keyword is current for keyword in owner.keywords):
            return _is_redaction_call(owner)
        if not any(argument is current for argument in owner.args):
            return False
        if _is_redaction_call(owner):
            return True
        if not (isinstance(owner.func, ast.Name) and owner.func.id in _TRANSPARENT_WRAPPERS):
            return False
        current = owner


def _enclosing_class(node: ast.AST, parents: dict[int, ast.AST]) -> ast.ClassDef | None:
    """The class that encloses ``node``, or ``None`` at module scope."""
    owner = parents.get(id(node))
    while owner is not None and not isinstance(owner, ast.ClassDef):
        owner = parents.get(id(owner))
    return owner


def _is_the_delivery_accessor(node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    """True only for the read inside ``WebhookTarget.delivery_url``.

    Scoped to the class, never to the name: a stray ``delivery_url`` is still a sink.
    """
    function = enclosing_function(node, parents)
    if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
        return False
    if function.name != "delivery_url":
        return False
    owner = _enclosing_class(function, parents)
    return isinstance(owner, ast.ClassDef) and owner.name == "WebhookTarget"


def raw_webhook_url_read_offenders(
    tree: ast.AST, path: pathlib.Path, *, exempt_sites: Collection[str]
) -> list[str]:
    """Every read of ``delivery_url()`` or of ``.raw`` on the admitted target.

    Both are attribute READS -- the old walk required an ``ast.Call``, so its
    ``.raw`` half could never fire (#1815).
    """
    if relative_posix(path) in exempt_sites:
        return []
    offenders: list[str] = []
    parents = parent_map(tree)
    for node in nodes_of(tree):
        if not isinstance(node, ast.Attribute):
            continue
        if node.attr == "delivery_url":
            offenders.append(
                offender_at(path, node, "delivery_url() read outside the delivery/persistence doors")
            )
        elif (
            node.attr == "raw"
            and _holder_name(tree, node.value) in _RAW_TARGET_HOLDERS
            and not _is_the_delivery_accessor(node, parents)
            and not _feeds_the_redaction_chokepoint(node, parents)
        ):
            offenders.append(offender_at(path, node, "WebhookTarget raw read outside the delivery door"))
    return offenders
