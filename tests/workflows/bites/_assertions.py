"""Shared assertion for the workflow rule bite tables."""

from __future__ import annotations

from collections.abc import Callable, Iterator

from tests.workflows._model import Job, Workflow, parent_workflow
from tests.workflows._policy import Finding, RuleId
from tests.workflows._rules import JOB_RULES


def _job_rule_id(rule: Callable[[Workflow, Job], Iterator[Finding]]) -> RuleId:
    matches = [item.name for item in JOB_RULES if item.check is rule]
    assert len(matches) == 1, f"{rule!r} is not one registered job rule"
    return matches[0]


def assert_rule_names_the_injected_violation(
    rule: Callable[[Workflow, Job], Iterator[Finding]], broken: Job, hint: str | None = None
) -> None:
    """One finding names the rule, its workflow and job, and optionally a message fragment."""
    expected = _job_rule_id(rule)
    parent = parent_workflow(broken)
    findings = list(rule(parent, broken))
    assert findings
    assert findings[0].workflow == broken.workflow
    assert findings[0].job == broken.key
    assert findings[0].rule is expected
    assert parent.path.name in findings[0].message
    if hint is not None:
        assert hint in findings[0].message, [f.message for f in findings]
