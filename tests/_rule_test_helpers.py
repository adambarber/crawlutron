"""Shared urljoin rule-test helpers on the declared support surface.

Kept here (tests/_*.py) so test modules import them instead of reaching into a
sibling test module's private names (#476's support-surface rule).
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Callable, Iterable, Sequence
from typing import TypedDict, Unpack

from tests.rules import Detector, Proof, Rule, Silent


def _calls_urljoin(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Flag every raw urljoin call, naming file, line, and property."""
    return [
        f"{path}:{node.lineno}: raw urljoin"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "urljoin"
    ]


class _UrljoinRuleKwargs(TypedDict, total=False):
    """The Rule fields a test overrides, spelled against the framework's aliases."""

    name: str
    find: Detector
    bite: Callable[[], Proof | Sequence[Proof]]
    summary: str
    excludes: frozenset[str]
    clean: Callable[[], Sequence[str | Silent]]
    scope: Callable[..., Iterable[tuple[pathlib.Path, ast.Module]]]
    allow_empty: bool
    empty_reason: str


def _urljoin_rule(**overrides: Unpack[_UrljoinRuleKwargs]) -> Rule:
    """A Rule whose detector flags raw urljoin, with overridable fields."""
    kwargs: _UrljoinRuleKwargs = {
        "name": "no_raw_urljoin",
        "find": _calls_urljoin,
        "bite": lambda: "def f(a, b):\n    return urljoin(a, b)\n",
        "summary": "URLs are joined only through the chokepoint",
        "excludes": frozenset(),
    }
    kwargs.update(overrides)
    return Rule(**kwargs)
