"""The workflow model parses the whole surface and fails closed on bad values."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from scripts.walk_primitives import files_on_disk
from tests.workflows._admission import Admitted
from tests.workflows._facts import CommandFacts, ExpressionFacts
from tests.workflows._model import (
    JOBS,
    PARSE_COUNT,
    WORKFLOW_DIR,
    WORKFLOWS,
    Job,
    Step,
    workflow,
)


def test_every_model_implements_the_admission_protocol() -> None:
    from tests.workflows._model import Job, Policy, Step, Workflow
    from tests.workflows._policy import Waiver

    for model in (Step, Job, Workflow, Policy, Waiver, CommandFacts, ExpressionFacts):
        assert isinstance(model, Admitted), f"{model.__name__} has no create/admit_or_none door"


def test_every_workflow_on_disk_parses_exactly_once() -> None:
    """The roster is the directory: a file the model skips is named, not counted to."""
    # Both sides walk the extension set GitHub accepts (`*.y*ml`); a `.yaml`
    # workflow must red the roster gate, never be counted as a missing parse.
    assert len(WORKFLOWS) == len(files_on_disk(WORKFLOW_DIR, "*.y*ml"))
    assert PARSE_COUNT == len(WORKFLOWS)
    assert len(JOBS) == sum(len(item.jobs) for item in WORKFLOWS)
    assert all(step.line > 0 for job in JOBS for step in job.steps)
    assert workflow("release").stem == "release"


def test_a_call_job_has_no_steps_and_a_runner_job_has_no_uses() -> None:
    assert all(bool(job.uses) != bool(job.steps) for job in JOBS)


def test_truthy_continue_on_error_is_unparseable_unless_waived() -> None:
    """Kills the accepted-bool mutant: neither the boolean nor its expression admission parses."""
    base = {"name": "Emit", "run": "true", "line": 1}
    with pytest.raises(ValidationError, match="continue-on-error"):
        Step.create({**base, "continue-on-error": True})
    with pytest.raises(ValidationError, match="continue-on-error"):
        Step.create({**base, "continue-on-error": "${{ true }}"})


def test_a_job_with_both_uses_and_steps_is_unparseable() -> None:
    with pytest.raises(ValidationError, match="either calls"):
        Job.create(
            {
                "key": "broken",
                "workflow": "ci",
                "line": 1,
                "uses": "$/.github/workflows/ci.yml",
                "steps": [{"run": "true", "line": 2}],
            }
        )
