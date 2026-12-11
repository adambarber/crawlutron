"""CI producer/consumer guard bites: each clause must fail on its own violation."""

from __future__ import annotations

import pytest

from tests.workflows._model import Job, Step, workflow
from tests.workflows._rules import ci_real_pbkdf2_door

_PRODUCER_KEYS = ("real-pbkdf2", "test-browser")


def _door_marker(job: Job) -> str:
    """The marker the producer's live run-tests door passes, read from ci.yml itself."""
    return str(next(step.with_.get("marker") for step in job.steps if step.uses and "run-tests" in step.uses))


def _coverage() -> Job:
    return workflow("ci").jobs["coverage"]


def _census_step(job: Job) -> Step | None:
    """The step that runs the census door, by the module it invokes."""
    return next((step for step in job.steps if step.run and "scripts.coverage_census" in step.run), None)


def _with_steps(job: Job, steps: tuple[Step, ...]) -> Job:
    return job.model_copy(update={"steps": steps})


def _without_census() -> Job:
    coverage = _coverage()
    census = _census_step(coverage)
    return _with_steps(coverage, tuple(step for step in coverage.steps if step is not census))


def _census_after_combine() -> Job:
    coverage = _coverage()
    census = _census_step(coverage)
    if census is None:
        return coverage
    rest = tuple(step for step in coverage.steps if step is not census)
    combine = next(index for index, step in enumerate(rest) if step.run and "coverage combine" in step.run)
    return _with_steps(coverage, (*rest[: combine + 1], census, *rest[combine + 1 :]))


def _census_reading_changes() -> Job:
    coverage = _coverage()
    census = _census_step(coverage)
    return _with_steps(
        coverage,
        tuple(
            step.model_copy(
                update={"env": {**step.env, "REAL_PBKDF2": "${{ needs.changes.outputs.real-pbkdf2 }}"}}
            )
            if step is census
            else step
            for step in coverage.steps
        ),
    )


@pytest.mark.parametrize(
    ("broken", "hint"),
    [
        (_without_census(), "scripts.coverage_census exactly once"),
        (_census_after_combine(), "before `coverage combine`"),
        (_census_reading_changes(), "changes filter"),
    ],
    ids=["deleted", "after-combine", "changes-env"],
)
def test_the_census_wiring_is_named_by_each_clause(broken: Job, hint: str) -> None:
    """Each measured hole reds on its own: absent, misordered, or fed a changes output."""
    messages = [finding.message for finding in ci_real_pbkdf2_door(workflow("ci"), broken)]
    assert any(hint in message for message in messages), messages


def _with_door_marker(job: Job, marker: str) -> Job:
    return job.model_copy(
        update={
            "steps": tuple(
                step.model_copy(update={"with_": {**step.with_, "marker": marker}})
                if step.uses and "run-tests" in step.uses
                else step
                for step in job.steps
            )
        }
    )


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


@pytest.mark.parametrize("key", _PRODUCER_KEYS)
def test_a_wrong_door_marker_on_either_producer_is_named(key: str) -> None:
    """Each producer's door marker is judged against that producer's own marker, from ci.yml."""
    producer = workflow("ci").jobs[key]
    live_marker = _door_marker(producer)
    sibling = next(other for other in _PRODUCER_KEYS if other != key)
    sibling_marker = _door_marker(workflow("ci").jobs[sibling])
    quiet = [finding.message for finding in ci_real_pbkdf2_door(workflow("ci"), producer)]
    assert not any("door must pass marker" in message for message in quiet), quiet
    messages = [
        finding.message
        for finding in ci_real_pbkdf2_door(workflow("ci"), _with_door_marker(producer, sibling_marker))
    ]
    assert any(f"{key} door must pass marker {live_marker}" in message for message in messages), messages


def test_an_unnamed_coverage_step_gated_on_changes_is_named_by_the_changes_clause() -> None:
    """The changes-filter clause must bite on its own: no exact-guard entry, only a changes guard."""
    coverage = workflow("ci").jobs["coverage"]
    broken = coverage.model_copy(
        update={
            "steps": tuple(
                step.model_copy(update={"if_": "${{ always() && needs.changes.outputs.image == 'true' }}"})
                if step.name == "Combine coverage data"
                else step
                for step in coverage.steps
            )
        }
    )
    messages = [finding.message for finding in ci_real_pbkdf2_door(workflow("ci"), broken)]
    assert any("gates measured data on a changes filter" in message for message in messages), messages
    assert not any("must carry exactly if:" in message for message in messages), messages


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
