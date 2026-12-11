"""CI producer/consumer guard bites: each clause must fail on its own violation."""

from __future__ import annotations

import pytest

from tests.workflows._model import workflow
from tests.workflows._rules import ci_real_pbkdf2_door

_PRODUCER_KEYS = ("real-pbkdf2", "test-browser")


@pytest.mark.parametrize("key", _PRODUCER_KEYS)
def test_a_job_level_if_on_either_test_producer_is_named(key: str) -> None:
    """Both producers run on every event; a job-level if is refused by the job's own name."""
    broken = workflow("ci").jobs[key].model_copy(update={"if_": "${{ github.event_name == 'push' }}"})
    messages = [finding.message for finding in ci_real_pbkdf2_door(workflow("ci"), broken)]
    assert any(f"{key} job must not carry a job-level if" in message for message in messages), messages


@pytest.mark.parametrize("key", _PRODUCER_KEYS)
def test_a_test_producer_that_needs_changes_is_named(key: str) -> None:
    """A producer reads no changes output, so a needs edge on changes is dead weight."""
    broken = workflow("ci").jobs[key].model_copy(update={"needs": ("changes",)})
    messages = [finding.message for finding in ci_real_pbkdf2_door(workflow("ci"), broken)]
    assert any(f"{key} job reads no changes output" in message for message in messages), messages


def test_a_changes_free_wrong_guard_is_named_by_the_exact_guard_clause() -> None:
    """The exact-guard clause must bite on its own, not only behind the changes clause."""
    coverage = workflow("ci").jobs["coverage"]
    broken = coverage.model_copy(
        update={
            "steps": tuple(
                step.model_copy(update={"if_": "${{ always() }}"})
                if step.name and str(step.name).startswith("Download real-pbkdf2")
                else step
                for step in coverage.steps
            )
        }
    )
    messages = [finding.message for finding in ci_real_pbkdf2_door(workflow("ci"), broken)]
    assert any("must carry exactly if:" in message for message in messages), messages
    assert not any("changes filter" in message for message in messages), messages


def test_the_test_browser_codecov_upload_keeps_its_skip_guard() -> None:
    """The test-browser upload is a producer consumer too: !cancelled() alone is refused."""
    coverage = workflow("ci").jobs["coverage"]
    broken = coverage.model_copy(
        update={
            "steps": tuple(
                step.model_copy(update={"if_": "${{ !cancelled() }}"})
                if step.name and str(step.name).startswith("Upload test-browser")
                else step
                for step in coverage.steps
            )
        }
    )
    messages = [finding.message for finding in ci_real_pbkdf2_door(workflow("ci"), broken)]
    assert any(
        "Upload test-browser" in message and "must carry exactly if:" in message for message in messages
    ), messages
