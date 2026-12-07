"""Every target rule holds on the live Makefile, not only on mutated copies."""

from __future__ import annotations

from tests._ci_contract import MAKEFILE_PATH
from tests.makefile._model import parse_makefile
from tests.makefile._rules import TARGET_RULES


def test_every_target_rule_holds_on_the_live_makefile() -> None:
    """A rule exercised only by its bite never sees the real file: apply all of them."""
    makefile = parse_makefile(MAKEFILE_PATH)
    findings = [
        finding
        for rule in TARGET_RULES
        for target in makefile.targets
        if rule.scope.matches(target)
        for finding in rule.check(makefile, target)
    ]
    assert not findings, [finding.message for finding in findings]
