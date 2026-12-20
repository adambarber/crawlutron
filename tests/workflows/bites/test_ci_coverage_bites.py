"""Coverage-floor bites: the CI coverage guard fails on every injected hole."""

from __future__ import annotations

import pytest

from tests.workflows._model import Job, Step, workflow
from tests.workflows._policy import RuleId
from tests.workflows._rules import (
    ci_coverage_checkout_history,
    ci_coverage_floors_enforced,
    ci_coverage_own_diff,
)
from tests.workflows.bites._assertions import assert_rule_names_the_injected_violation


def _ci_coverage() -> Job:
    return workflow("ci").jobs["coverage"]


def _coverage_with_steps(steps: tuple[Step, ...]) -> Job:
    return _ci_coverage().model_copy(update={"steps": steps})


def _step_running(needle: str) -> Step:
    return next(step for step in _ci_coverage().steps if step.run and needle in step.run)


def _enforce_before_combine() -> Job:
    """The live coverage job with the floor step moved ahead of the combine."""
    enforce = _step_running("scripts.coverage_gate")
    combine = _step_running("coverage combine")
    rest = tuple(step for step in _ci_coverage().steps if step is not enforce)
    index = rest.index(combine)
    return _coverage_with_steps((*rest[:index], enforce, *rest[index:]))


def _enforce_after_report() -> Job:
    """The live coverage job with the floor step moved past the reports."""
    enforce = _step_running("scripts.coverage_gate")
    report = _step_running("scripts.coverage_reports")
    rest = tuple(step for step in _ci_coverage().steps if step is not enforce)
    index = rest.index(report)
    return _coverage_with_steps((*rest[: index + 1], enforce, *rest[index + 1 :]))


def _without_step(needle: str) -> Job:
    return _coverage_with_steps(
        tuple(step for step in _ci_coverage().steps if not (step.run and needle in step.run))
    )


def _append_to_run(needle: str, suffix: str) -> Job:
    return _coverage_with_steps(
        tuple(
            step.model_copy(update={"run": f"{step.run}{suffix}"})
            if step.run and needle in step.run
            else step
            for step in _ci_coverage().steps
        )
    )


def _replace_run(needle: str, run: str) -> Job:
    return _coverage_with_steps(
        tuple(
            step.model_copy(update={"run": run}) if step.run and needle in step.run else step
            for step in _ci_coverage().steps
        )
    )


def _set_step_if(needle: str, value: str) -> Job:
    return _coverage_with_steps(
        tuple(
            step.model_copy(update={"if_": value}) if step.run and needle in step.run else step
            for step in _ci_coverage().steps
        )
    )


def _appended_step(run: str) -> Job:
    extra = Step.create({"name": "Second combine", "run": run, "line": 99})
    return _coverage_with_steps((*_ci_coverage().steps, extra))


_COVERAGE_FLOOR_BITES = (
    (ci_coverage_floors_enforced, _without_step("scripts.coverage_gate"), "does not enforce"),
    (
        ci_coverage_floors_enforced,
        _replace_run("scripts.coverage_gate", ".venv/bin/python -m scripts.coverage_floor_gate"),
        "does not enforce scripts.coverage_gate",
    ),
    (
        ci_coverage_floors_enforced,
        _replace_run("scripts.coverage_floor_gate", ".venv/bin/python -m scripts.coverage_gate"),
        "does not enforce scripts.coverage_floor_gate",
    ),
    (
        ci_coverage_floors_enforced,
        _enforce_before_combine(),
        "does not run after `coverage combine`",
    ),
    (
        ci_coverage_floors_enforced,
        _enforce_after_report(),
        "does not run before the coverage reports",
    ),
    (
        ci_coverage_floors_enforced,
        _without_step("coverage combine"),
        "does not run after `coverage combine`",
    ),
    (
        ci_coverage_floors_enforced,
        _without_step("scripts.coverage_reports"),
        "does not run before the coverage reports",
    ),
    (
        ci_coverage_floors_enforced,
        _replace_run(
            "scripts.coverage_gate",
            "# .venv/bin/python -m scripts.coverage_gate\n# .venv/bin/python -m scripts.coverage_floor_gate",
        ),
        "does not enforce",
    ),
    (
        ci_coverage_floors_enforced,
        _replace_run(
            "scripts.coverage_gate",
            "! .venv/bin/python -m scripts.coverage_gate && .venv/bin/python -m scripts.coverage_floor_gate",
        ),
        "does not enforce scripts.coverage_gate",
    ),
    (
        ci_coverage_floors_enforced,
        _append_to_run("scripts.coverage_gate", " || true"),
        "does not enforce",
    ),
    (
        ci_coverage_floors_enforced,
        _replace_run(
            "scripts.coverage_gate",
            "echo -m scripts.coverage_gate && .venv/bin/python -m scripts.coverage_floor_gate",
        ),
        "does not enforce scripts.coverage_gate",
    ),
    (
        ci_coverage_floors_enforced,
        _append_to_run("scripts.coverage_gate", " --help"),
        "does not enforce",
    ),
    (
        ci_coverage_floors_enforced,
        _append_to_run("scripts.coverage_gate", " && .venv/bin/python -m scripts.coverage_bogus_gate"),
        "undeclared door scripts.coverage_bogus_gate",
    ),
    (
        ci_coverage_floors_enforced,
        _replace_run(
            "coverage combine",
            ".venv/bin/python -m scripts.coverage_gate && .venv/bin/python -m coverage combine",
        ),
        "does not run after `coverage combine`",
    ),
    (
        ci_coverage_floors_enforced,
        _coverage_with_steps(
            tuple(
                step.model_copy(update={"if_": None})
                if step.run and "scripts.coverage_reports" in step.run
                else step
                for step in _ci_coverage().steps
            )
        ),
        "give the report step",
    ),
    (
        ci_coverage_floors_enforced,
        _append_to_run("scripts.coverage_gate", " | tee /dev/null"),
        "does not enforce",
    ),
    (
        ci_coverage_floors_enforced,
        _set_step_if("scripts.coverage_gate", "${{ false }}"),
        "may be skipped",
    ),
    (
        ci_coverage_floors_enforced,
        _appended_step(".venv/bin/python -m coverage combine"),
        "does not run after `coverage combine`",
    ),
)


@pytest.mark.parametrize(("rule", "broken", "hint"), _COVERAGE_FLOOR_BITES)
def test_the_coverage_floor_rule_names_each_breach(rule, broken: Job, hint: str) -> None:
    assert_rule_names_the_injected_violation(rule, broken, hint)


_REFUSED_OPERATORS = (
    " | tee /dev/null",
    " &",
    " || true",
    "; true",
    " ||true",
    " |cat",
    " &true",
)


@pytest.mark.parametrize("operator", _REFUSED_OPERATORS)
def test_a_door_that_can_swallow_its_failure_is_refused(operator: str) -> None:
    """Every operator that can hide a floor breach reds, spaced or glued."""
    broken = _append_to_run("scripts.coverage_gate", operator)
    findings = list(ci_coverage_floors_enforced(workflow("ci"), broken))
    assert findings
    assert "does not enforce" in findings[0].message


def _move_own_diff_before(needle: str) -> Job:
    return _move_own_diff(needle, after=False)


def _move_own_diff_after(needle: str) -> Job:
    return _move_own_diff(needle, after=True)


def _move_own_diff(needle: str, *, after: bool) -> Job:
    own = _step_running("scripts.coverage_own_diff")
    anchor = _step_running(needle)
    rest = tuple(step for step in _ci_coverage().steps if step is not own)
    index = rest.index(anchor) + (1 if after else 0)
    return _coverage_with_steps((*rest[:index], own, *rest[index:]))


def _own_diff_env(base_sha: str | None) -> Job:
    def change(step: Step) -> Step:
        env = {key: value for key, value in step.env.items() if key != "BASE_SHA"}
        if base_sha is not None:
            env["BASE_SHA"] = base_sha
        return step.model_copy(update={"env": env})

    return _setup_own_diff_step(change)


def _own_diff_step_if(value: str) -> Job:
    return _setup_own_diff_step(lambda step: step.model_copy(update={"if_": value}))


def _setup_own_diff_step(transform) -> Job:
    return _coverage_with_steps(
        tuple(
            transform(step) if step.run and "scripts.coverage_own_diff" in step.run else step
            for step in _ci_coverage().steps
        )
    )


_OWN_DIFF_BITES = (
    (
        ci_coverage_own_diff,
        _without_step("scripts.coverage_own_diff"),
        "must run scripts.coverage_own_diff exactly once",
    ),
    (
        ci_coverage_own_diff,
        _coverage_with_steps((*_ci_coverage().steps, _step_running("scripts.coverage_own_diff"))),
        "must run scripts.coverage_own_diff exactly once",
    ),
    (
        ci_coverage_own_diff,
        _move_own_diff_before("coverage combine"),
        "does not run after `coverage combine`",
    ),
    (
        ci_coverage_own_diff,
        _move_own_diff_before("scripts.coverage_gate"),
        "does not run after scripts.coverage_floor_gate",
    ),
    (
        ci_coverage_own_diff,
        _move_own_diff_after("scripts.coverage_reports"),
        "does not run before the coverage reports",
    ),
    (
        ci_coverage_own_diff,
        _replace_run(
            "scripts.coverage_own_diff",
            ".venv/bin/python -m scripts.coverage_own_diff --base origin/main",
        ),
        "run must be",
    ),
    (
        ci_coverage_own_diff,
        _own_diff_env("${{ github.event.before }}"),
        "BASE_SHA env must be",
    ),
    (
        ci_coverage_own_diff,
        _own_diff_env(None),
        "BASE_SHA env must be",
    ),
    (
        ci_coverage_own_diff,
        _append_to_run("scripts.coverage_own_diff", " || true"),
        "exit code can be swallowed",
    ),
    (
        ci_coverage_own_diff,
        _append_to_run("scripts.coverage_own_diff", " --help"),
        "exit code can be swallowed",
    ),
    (
        ci_coverage_own_diff,
        _own_diff_step_if("${{ false }}"),
        "may be skipped",
    ),
)


@pytest.mark.parametrize(("rule", "broken", "hint"), _OWN_DIFF_BITES)
def test_the_own_diff_rule_names_each_breach(rule, broken: Job, hint: str) -> None:
    assert_rule_names_the_injected_violation(rule, broken, hint)


def _coverage_checkout() -> Step:
    return next(
        step for step in _ci_coverage().steps if step.uses and step.uses.startswith("actions/checkout@")
    )


def _set_checkout_fetch_depth(value: object | None) -> Job:
    def edit(step: Step) -> Step:
        if not (step.uses and step.uses.startswith("actions/checkout@")):
            return step
        values = {key: item for key, item in step.with_.items() if key != "fetch-depth"}
        if value is not None:
            values["fetch-depth"] = value
        return step.model_copy(update={"with_": values})

    return _coverage_with_steps(tuple(edit(step) for step in _ci_coverage().steps))


def _without_coverage_checkout() -> Job:
    return _coverage_with_steps(
        tuple(
            step
            for step in _ci_coverage().steps
            if not (step.uses and step.uses.startswith("actions/checkout@"))
        )
    )


def _coverage_checkout_after_own_diff() -> Job:
    checkout = _coverage_checkout()
    own = _step_running("scripts.coverage_own_diff")
    rest = tuple(step for step in _ci_coverage().steps if step is not checkout)
    index = rest.index(own) + 1
    return _coverage_with_steps((*rest[:index], checkout, *rest[index:]))


def _duplicate_coverage_checkout() -> Job:
    checkout = _coverage_checkout()
    extra = checkout.model_copy(update={"line": 99})
    return _coverage_with_steps((*_ci_coverage().steps, extra))


_CHECKOUT_HISTORY_BITES = (
    (
        ci_coverage_checkout_history,
        _set_checkout_fetch_depth("1"),
        "fetch-depth must be 0",
    ),
    (
        ci_coverage_checkout_history,
        _set_checkout_fetch_depth(1),
        "fetch-depth must be 0",
    ),
    (
        ci_coverage_checkout_history,
        _set_checkout_fetch_depth(None),
        "fetch-depth must be 0",
    ),
    (
        ci_coverage_checkout_history,
        _set_checkout_fetch_depth("00"),
        "fetch-depth must be 0",
    ),
    (
        ci_coverage_checkout_history,
        _set_checkout_fetch_depth(False),
        "fetch-depth must be 0",
    ),
    (
        ci_coverage_checkout_history,
        _without_coverage_checkout(),
        "must check out exactly once with fetch-depth 0",
    ),
    (
        ci_coverage_checkout_history,
        _duplicate_coverage_checkout(),
        "must check out exactly once with fetch-depth 0",
    ),
    (
        ci_coverage_checkout_history,
        _coverage_checkout_after_own_diff(),
        "must precede scripts.coverage_own_diff",
    ),
)


@pytest.mark.parametrize(("rule", "broken", "hint"), _CHECKOUT_HISTORY_BITES)
def test_the_coverage_checkout_history_rule_names_each_breach(rule, broken: Job, hint: str) -> None:
    assert_rule_names_the_injected_violation(rule, broken, hint)


def test_the_live_coverage_checkout_satisfies_its_history_rule() -> None:
    """Live quiet: ci.yml's coverage checkout is the single fetch-depth 0 step before own-diff."""
    live = workflow("ci")
    assert list(ci_coverage_checkout_history(live, live.jobs["coverage"])) == []


def test_a_zero_fetch_depth_accepts_both_int_and_string_zero() -> None:
    """String/int-safe: both YAML int 0 and string '0' clear the fetch-depth check."""
    for depth in (0, "0"):
        broken = _set_checkout_fetch_depth(depth)
        assert list(ci_coverage_checkout_history(workflow("ci"), broken)) == []
    assert list(ci_coverage_checkout_history(workflow("ci"), _ci_coverage())) == []


def test_coverage_checkout_history_findings_name_exact_lines_and_messages() -> None:
    """Exact failure matrix: job/step lines and fetch-depth wording are pinned."""
    live = workflow("ci")
    checkout = _coverage_checkout()
    path = live.path
    depth = list(ci_coverage_checkout_history(live, _set_checkout_fetch_depth("1")))
    assert [(item.rule, item.line, item.message) for item in depth] == [
        (
            RuleId.CI_COVERAGE_FETCH_DEPTH.value,
            checkout.line,
            f"{path}:{checkout.line}: coverage checkout fetch-depth must be 0 for own-diff",
        )
    ]
    missing = list(ci_coverage_checkout_history(live, _without_coverage_checkout()))
    assert [(item.rule, item.line, item.message) for item in missing] == [
        (
            RuleId.CI_COVERAGE_FETCH_DEPTH.value,
            live.jobs["coverage"].line,
            f"{path}:{live.jobs['coverage'].line}: coverage must check out exactly once "
            "with fetch-depth 0 for own-diff",
        )
    ]
    duplicate = list(ci_coverage_checkout_history(live, _duplicate_coverage_checkout()))
    assert duplicate == missing
    moved = list(ci_coverage_checkout_history(live, _coverage_checkout_after_own_diff()))
    assert [(item.rule, item.line, item.message) for item in moved] == [
        (
            RuleId.CI_COVERAGE_FETCH_DEPTH.value,
            checkout.line,
            f"{path}:{checkout.line}: coverage checkout fetch-depth 0 must precede scripts.coverage_own_diff",
        )
    ]
