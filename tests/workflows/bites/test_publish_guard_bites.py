"""Publish-token bites: absence, order, and a leak are each named."""

from __future__ import annotations

import pytest

from tests.workflows._model import Job, Step, Workflow, workflow
from tests.workflows._policy import Finding
from tests.workflows._publish_rules import publish_requires_token_secret

_PIN = "a" * 40
_TOKEN = "${{ secrets.TOKEN }}"
_GUARD_RUN = 'if [ -z "$TOKEN" ]; then\n  echo "::error::TOKEN is empty"\n  exit 1\nfi\n'
_LIVE = (("ci", "testpypi"), ("release", "publish"))
_DECOY_EXIT = (
    'if [ -z "$TOKEN" ]; then\n  echo "::error::TOKEN is empty"\nelse\n  exit 1\nfi\n'
    "if false; then\n  exit 1\nfi\n"
)


def _guard(run: str = _GUARD_RUN, env: dict[str, object] | None = None, if_: str | None = None) -> Step:
    raw: dict[str, object] = {
        "name": "Refuse",
        "line": 120,
        "env": {"TOKEN": _TOKEN} if env is None else env,
        "run": run,
    }
    if if_ is not None:
        raw["if"] = if_
    return Step.create(raw)


def _publish(with_: dict[str, object] | None = None) -> Step:
    return Step.create(
        {
            "name": "Publish",
            "line": 130,
            "uses": f"pypa/gh-action-pypi-publish@{_PIN}",
            "with": {"password": _TOKEN} if with_ is None else with_,
        }
    )


def _job(*steps: Step) -> Job:
    return Job.create(
        {
            "key": "publish",
            "workflow": "release",
            "line": 100,
            "runs-on": "ubuntu-24.04",
            "timeout-minutes": 10,
            "steps": list(steps),
        }
    )


def _workflow(job: Job) -> Workflow:
    return Workflow.create(
        {
            "stem": "release",
            "path": ".github/workflows/release.yml",
            "name": "release",
            "on": {"push": {}},
            "jobs": {job.key: job},
        }
    )


def _findings(*steps: Step) -> list[Finding]:
    job = _job(*steps)
    return list(publish_requires_token_secret(_workflow(job), job))


def _live_guard(job: Job) -> Step:
    return next(step for step in job.steps if step.env and "-z" in (step.run or ""))


@pytest.mark.parametrize(("stem", "key"), _LIVE)
def test_deleting_the_guard_from_a_publish_job_is_named(stem: str, key: str) -> None:
    live = workflow(stem)
    job = live.jobs[key]
    guard = _live_guard(job)
    broken = job.model_copy(update={"steps": tuple(step for step in job.steps if step is not guard)})
    findings = list(publish_requires_token_secret(live, broken))
    assert findings
    assert findings[0].rule == "publish-requires-token-secret"
    assert "no empty-token guard" in findings[0].message
    assert live.path.name in findings[0].message


@pytest.mark.parametrize(("stem", "key"), _LIVE)
def test_a_guard_after_the_publish_step_is_named_as_misordered(stem: str, key: str) -> None:
    live = workflow(stem)
    job = live.jobs[key]
    guard = _live_guard(job)
    others = tuple(step for step in job.steps if step is not guard)
    broken = job.model_copy(update={"steps": (*others, guard)})
    findings = list(publish_requires_token_secret(live, broken))
    assert findings
    assert "after the publish step" in findings[0].message


@pytest.mark.parametrize(
    "leak",
    ['echo "$TOKEN"\n', 'echo "::error::${TOKEN}"\n', 'echo "${{ secrets.TOKEN }}"\n'],
)
def test_a_guard_that_expands_the_secret_outside_the_presence_test_is_named(leak: str) -> None:
    findings = _findings(_guard(run=_GUARD_RUN + leak), _publish())
    assert findings
    assert "expands the secret outside" in findings[0].message


def test_an_exit_outside_the_presence_branch_does_not_satisfy_the_guard() -> None:
    findings = _findings(_guard(run=_DECOY_EXIT), _publish())
    assert findings
    assert "exit non-zero inside the -z branch" in findings[0].message


def test_an_exit_only_in_the_else_branch_does_not_satisfy_the_guard() -> None:
    run = 'if [ -z "$TOKEN" ]; then\n  echo "::error::TOKEN is empty"\nelse\n  exit 1\nfi\n'
    findings = _findings(_guard(run=run), _publish())
    assert findings
    assert "exit non-zero inside the -z branch" in findings[0].message


def test_an_error_outside_the_presence_branch_does_not_satisfy_the_guard() -> None:
    run = 'echo "::error::TOKEN is empty"\nif [ -z "$TOKEN" ]; then\n  exit 1\nfi\n'
    findings = _findings(_guard(run=run), _publish())
    assert findings
    assert "::error:: inside the -z branch" in findings[0].message


@pytest.mark.parametrize(
    "expression",
    [
        'echo "${{ env.TOKEN }}"\n',
        'echo "${{ secrets.TOKEN }}"\n',
        'echo "${{ github.event.inputs.token }}"\n',
    ],
)
def test_a_guard_that_expands_a_workflow_expression_is_named(expression: str) -> None:
    findings = _findings(_guard(run=_GUARD_RUN + expression), _publish())
    assert findings
    assert "expands a ${{ }} workflow expression" in findings[0].message


def test_a_decoy_branch_beside_a_complete_guard_stays_quiet() -> None:
    assert not _findings(_guard(run=_GUARD_RUN + "if false; then\n  exit 1\nfi\n"), _publish())


def test_a_guard_without_the_presence_test_is_named() -> None:
    findings = _findings(_guard(run='echo "::error::TOKEN"\nexit 1\n'), _publish())
    assert findings
    assert "never tests the secret with -z" in findings[0].message


@pytest.mark.parametrize(
    "comment",
    ["  # bail fi\n", "  # if empty\n", "  # otherwise else\n"],
)
def test_a_comment_holding_a_structure_word_does_not_break_the_guard(comment: str) -> None:
    """A shell comment is text, never an if/else/fi token."""
    run = 'if [ -z "$TOKEN" ]; then\n' + comment + '  echo "::error::TOKEN is empty"\n  exit 1\nfi\n'
    assert not _findings(_guard(run=run), _publish())


def test_a_guard_using_the_and_brace_idiom_is_accepted() -> None:
    """`[ -z ... ] && { ... }` is the same refusal as the if/then form."""
    run = '[ -z "$TOKEN" ] && {\n  echo "::error::TOKEN is empty"\n  exit 1\n}\n'
    assert not _findings(_guard(run=run), _publish())


def test_a_guard_using_a_default_expansion_presence_test_is_accepted() -> None:
    """`-z "${TOKEN:-}"` is still the empty-token shape."""
    run = 'if [ -z "${TOKEN:-}" ]; then\n  echo "::error::TOKEN is empty"\n  exit 1\nfi\n'
    assert not _findings(_guard(run=run), _publish())


def test_a_bare_presence_test_without_a_branch_is_named() -> None:
    """A `-z` test that refuses nothing is not a guard."""
    findings = _findings(_guard(run='[ -z "$TOKEN" ] || exit 1\n'), _publish())
    assert findings
    assert "never tests the secret with -z" in findings[0].message


def test_an_unterminated_brace_branch_is_named() -> None:
    """A guard whose `{` never closes cannot be trusted to run its refusal."""
    run = '[ -z "$TOKEN" ] && {\n  echo "::error::empty"\n  exit 1\n'
    findings = _findings(_guard(run=run), _publish())
    assert findings
    assert "never tests the secret with -z" in findings[0].message


def test_an_unquoted_expansion_inside_the_brace_body_stays_quiet() -> None:
    """A `${OTHER}` inside the branch is not the secret and does not unbalance the brace walk."""
    run = '[ -z "$TOKEN" ] && { echo ${OTHER}; echo "::error::empty"; exit 1; }\n'
    assert not _findings(_guard(run=run), _publish())


def test_a_guard_nested_in_a_never_taken_branch_is_named() -> None:
    """A guard that only runs inside `if false` can be skipped, so it is refused."""
    run = (
        "if false; then\n"
        '  if [ -z "$TOKEN" ]; then\n'
        '    echo "::error::TOKEN is empty"\n'
        "    exit 1\n"
        "  fi\n"
        "fi\n"
    )
    findings = _findings(_guard(run=run), _publish())
    assert findings
    assert "nested" in findings[0].message


def test_a_guard_that_can_skip_itself_is_named() -> None:
    findings = _findings(_guard(if_="${{ false }}"), _publish())
    assert findings
    assert "step-level if" in findings[0].message


def test_a_guard_without_a_named_error_is_named() -> None:
    findings = _findings(_guard(run='if [ -z "$TOKEN" ]; then\n  exit 1\nfi\n'), _publish())
    assert findings
    assert "::error::" in findings[0].message


def test_a_guard_that_does_not_exit_non_zero_is_named() -> None:
    findings = _findings(_guard(run='if [ -z "$TOKEN" ]; then\n  echo "::error::empty"\nfi\n'), _publish())
    assert findings
    assert "exit non-zero" in findings[0].message


def test_an_action_standing_where_the_guard_belongs_is_named() -> None:
    gate = Step.create(
        {"name": "Gate", "line": 120, "uses": f"actions/github-script@{_PIN}", "env": {"TOKEN": _TOKEN}}
    )
    findings = _findings(gate, _publish())
    assert findings
    assert "guard is an action" in findings[0].message


def test_a_step_binding_another_secret_is_not_the_guard() -> None:
    elsewhere = _guard(env={"OTHER": "${{ secrets.OTHER }}"})
    findings = _findings(elsewhere, _publish())
    assert findings
    assert "the guard is nowhere" in findings[0].message
    assert _findings(_guard(env={"TOKEN": 5}), _publish())


def test_the_expression_may_be_spaced_differently_on_both_sides() -> None:
    spaced = "${{secrets.TOKEN}}"
    step = _guard(env={"TOKEN": spaced})
    assert not _findings(step, _publish({"password": spaced}))


def test_a_braced_presence_test_and_any_non_zero_exit_are_accepted() -> None:
    braced = 'if [ -z "${TOKEN}" ]; then\n  echo "::error::empty"\n  exit 2\nfi\n'
    assert not _findings(_guard(run=braced), _publish())


def test_a_publish_step_with_no_password_is_left_to_the_token_decision() -> None:
    assert _findings(_guard(), _publish({"packages-dir": "dist/"})) == []
    assert _findings(_guard(), _publish({"password": "literal"})) == []


def test_a_job_that_publishes_nothing_is_quiet() -> None:
    battery = workflow("ci").jobs["battery"]
    assert not list(publish_requires_token_secret(workflow("ci"), battery))


@pytest.mark.parametrize(("stem", "key"), _LIVE)
def test_the_live_publish_jobs_guard_before_uploading(stem: str, key: str) -> None:
    live = workflow(stem)
    job = live.jobs[key]
    assert not list(publish_requires_token_secret(live, job))
    guard = _live_guard(job)
    publish = next(step for step in job.steps if step.uses and "gh-action-pypi-publish" in step.uses)
    assert guard.line < publish.line
    secret = next(iter(guard.env.values()))
    assert secret == publish.with_["password"]
    assert "no OIDC fallback" in (guard.run or "")
    assert publish.with_.get("attestations") is False
