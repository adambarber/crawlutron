"""Regress #1696: a rule whose walk yields nothing must red, never pass."""

from __future__ import annotations

import pathlib

import pytest

from tests._rule_test_helpers import _urljoin_rule
from tests.chokepoint_walks import tree_paths_under
from tests.rules import RuleScope


class TestRuleVacuity:
    """Regress #1696: a rule whose walk yields nothing must red, never pass."""

    def test_an_empty_walk_reds_naming_the_rule(self, tmp_path: pathlib.Path):
        """A rule scoped to a nonexistent directory has an empty walk; trees() must
        fail naming the rule, so a doubled path like tests/tests cannot green."""
        rule = _urljoin_rule(
            name="no_such_tree",
            scope=RuleScope(paths=tree_paths_under(tmp_path / "does_not_exist")),
        )
        with pytest.raises(AssertionError, match="no_such_tree"):
            rule.trees()

    def test_an_explicitly_allowed_empty_walk_passes(self, tmp_path: pathlib.Path):
        """allow_empty=True with a reason opts out of the vacuity check."""
        rule = _urljoin_rule(
            name="deliberately_empty",
            allow_empty=True,
            empty_reason="no Python files exist under this root in the current layout",
            scope=RuleScope(paths=tree_paths_under(tmp_path / "does_not_exist")),
        )
        assert rule.trees() == ()

    def test_allow_empty_without_reason_is_rejected(self):
        """allow_empty=True without empty_reason cannot be constructed."""
        with pytest.raises(ValueError, match="empty_reason"):
            _urljoin_rule(
                name="bad_empty",
                allow_empty=True,
                scope=RuleScope(paths=tree_paths_under(pathlib.Path("/nonexistent"))),
            )
