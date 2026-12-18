"""Nightly coverage handoff, derived from the live test-door definition."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

import pytest

from tests._coverage_contract import (
    action_coverage_flags,
    action_exec_lines,
    action_literal_cov_flags,
    derived_flags,
    run_helper,
)
from tests.chokepoint_paths import REPO_ROOT
from tests.workflows._model import Step, parse_document, workflow

_DOOR = REPO_ROOT / ".github" / "actions" / "run-tests" / "action.yml"


def _door_step() -> Step:
    raw, index = parse_document(_DOOR)
    if not isinstance(raw, Mapping):
        raise AssertionError(f"{_DOOR.name} is not a mapping")
    runs = raw.get("runs")
    if not isinstance(runs, Mapping):
        raise AssertionError(f"{_DOOR.name} has no runs block")
    steps = runs.get("steps")
    if not isinstance(steps, Sequence) or isinstance(steps, (str, bytes)):
        raise AssertionError(f"{_DOOR.name} has no composite steps")
    for number, item in enumerate(steps):
        if not isinstance(item, Mapping):
            continue
        line = index.get(("runs", "steps", str(number)), 0)
        admitted = Step.admit_or_none({**item, "line": line})
        if admitted is not None and admitted.run and "pytest" in admitted.run:
            return admitted
    raise AssertionError(f"{_DOOR.name} has no pytest door step")


_COVERAGE_FILE = re.compile(r"""COVERAGE_FILE=["']?([^"'\n]+)""")


def _door_fragment() -> str:
    """The coverage fragment the door writes, from its env or its exported shell variable."""
    step = _door_step()
    for key, value in step.env.items():
        if str(key) == "COVERAGE_FILE":
            return str(value)
    match = _COVERAGE_FILE.search(step.run or "")
    if match is None:
        raise AssertionError(f"{_DOOR.name} has no COVERAGE_FILE")
    return match.group(1)


def test_door_emits_a_hidden_coverage_fragment() -> None:
    """Mutant: a dropped migrations flag or hardcoded argv reds this exact-set row."""
    run = _door_step().run or ""
    expected = derived_flags()
    assert run_helper() == expected
    assert action_coverage_flags() == expected
    for line in action_exec_lines():
        assert '"${COV_ARGS[@]}"' in line, line
    assert not action_literal_cov_flags(), action_literal_cov_flags()
    assert "--cov-report=" in run
    assert "-o addopts=" not in run
    fragment = _door_fragment()
    assert fragment.startswith(".coverage."), fragment
    assert "github.job" in fragment, f"the fragment must stay per job, got {fragment!r}"


@pytest.mark.parametrize("browser", [False, True])
def test_door_shell_expands_the_derived_cov_args_into_pytest_argv(tmp_path, browser: bool) -> None:
    """Mutant: dropping COV_ARGS from either exec leg leaves pytest argv without derived flags."""
    from tests.workflows._door import door_argv

    argv = door_argv(tmp_path, marker="not (browser or slow or real_pbkdf2)", browser=browser)
    flags = tuple(token for token in argv if token.startswith("--cov="))
    assert flags == derived_flags()


def test_door_refuses_an_empty_helper_result_before_running_pytest(tmp_path) -> None:
    """Mutant: removing the guard's exit 1 lets empty COV_ARGS run pytest and exit success."""
    from tests.workflows._door import door_process

    completed = door_process(tmp_path, helper_stdout="")
    expected = "run-tests: refusing success: coverage source helper emitted no --cov flags"
    assert completed.returncode != 0
    assert completed.stderr.strip() == expected
    assert not (tmp_path / "calls.log").exists()


def test_producer_uploads_the_door_fragment() -> None:
    producer = workflow("nightly").jobs["test"]
    assert any(step.uses and "run-tests" in step.uses for step in producer.steps)
    uploads = [
        step
        for step in producer.steps
        if step.uses and "upload-artifact" in step.uses and step.with_.get("name") == "coverage-data-nightly"
    ]
    assert len(uploads) == 1
    upload = uploads[0]
    assert str(upload.with_.get("path")) == ".coverage*"
    assert upload.with_.get("include-hidden-files") is True
    assert upload.with_.get("if-no-files-found") == "error"
    assert "always()" in str(upload.if_)


def test_producer_does_not_report_from_an_uncombined_fragment() -> None:
    producer = workflow("nightly").jobs["test"]
    assert not [step for step in producer.steps if step.run and "scripts.coverage_reports" in step.run]


def test_consumer_combines_before_reporting() -> None:
    consumer = workflow("nightly").jobs["coverage"]
    runs = [step.run or "" for step in consumer.steps]
    combine = next(i for i, run in enumerate(runs) if "coverage combine" in run)
    reports = next(i for i, run in enumerate(runs) if "scripts.coverage_reports" in run)
    assert combine < reports
    downloads = [step for step in consumer.steps if step.uses and "download-artifact" in step.uses]
    assert any(step.with_.get("name") == "coverage-data-nightly" for step in downloads)
