"""Shared assertion for the workflow rule bite tables."""

from __future__ import annotations

from tests.workflows._model import Job, parent_workflow


def assert_rule_names_the_injected_violation(rule, broken: Job, hint: str | None = None) -> None:
    """One finding names the rule, its workflow and job, and optionally a message fragment."""
    parent = parent_workflow(broken)
    findings = list(rule(parent, broken))
    assert findings
    assert findings[0].workflow == broken.workflow
    assert findings[0].job == broken.key
    assert findings[0].rule == rule.__name__.replace("_", "-")
    assert parent.path.name in findings[0].message
    if hint is not None:
        assert any(hint in finding.message for finding in findings), [f.message for f in findings]
