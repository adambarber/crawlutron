"""Regress #1696: a rule whose walk yields nothing must red, never pass."""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Callable, Iterable
from typing import TypedDict, Unpack

import pytest

from tests.chokepoint_walks import trees_under
from tests.rules import Detector, Proof, Rule


class _UrljoinRuleKwargs(TypedDict, total=False):
    name: str
    find: Detector
    bite: Callable[[], Proof | list[Proof]]
    summary: str
    excludes: frozenset[str]
    allow_empty: bool
    empty_reason: str
    scope: Callable[..., Iterable[tuple[pathlib.Path, ast.Module]]] | None


def _calls_urljoin(tree: ast.Module, path: pathlib.Path) -> list[str]:
    return [
        f"{path}:{node.lineno}: raw urljoin"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "urljoin"
    ]


def _urljoin_rule(**overrides: Unpack[_UrljoinRuleKwargs]) -> Rule:
    kwargs: _UrljoinRuleKwargs = {
        "name": "no_raw_urljoin",
        "find": _calls_urljoin,
        "bite": lambda: "def f(a, b):\n    return urljoin(a, b)\n",
        "summary": "URLs are joined only through the chokepoint",
        "excludes": frozenset(),
    }
    kwargs.update(overrides)
    return Rule(**kwargs)


class TestRuleVacuity:
    """Regress #1696: a rule whose walk yields nothing must red, never pass."""

    def test_an_empty_walk_reds_naming_the_rule(self, tmp_path: pathlib.Path):
        """A rule scoped to a nonexistent directory has an empty walk; trees() must
        fail naming the rule, so a doubled path like tests/tests cannot green."""
        rule = _urljoin_rule(
            name="no_such_tree",
            scope=lambda *, exclude: trees_under(tmp_path / "does_not_exist"),
        )
        with pytest.raises(AssertionError, match="no_such_tree"):
            rule.trees()

    def test_an_explicitly_allowed_empty_walk_passes(self, tmp_path: pathlib.Path):
        """allow_empty=True with a reason opts out of the vacuity check."""
        rule = _urljoin_rule(
            name="deliberately_empty",
            allow_empty=True,
            empty_reason="no Python files exist under this root in the current layout",
            scope=lambda *, exclude: trees_under(tmp_path / "does_not_exist"),
        )
        assert rule.trees() == ()

    def test_allow_empty_without_reason_is_rejected(self):
        """allow_empty=True without empty_reason cannot be constructed."""
        with pytest.raises(ValueError, match="empty_reason"):
            _urljoin_rule(
                name="bad_empty",
                allow_empty=True,
                scope=lambda *, exclude: trees_under(pathlib.Path("/nonexistent")),
            )
