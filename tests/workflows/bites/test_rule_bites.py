"""Every rule is proved to fail on an injected violation."""

from __future__ import annotations

import importlib
import pathlib
import pkgutil
import types

import pytest

from tests.workflows._model import (
    Job,
    Step,
    Workflow,
    parent_workflow,
    workflow,
)
from tests.workflows._policy import RuleId
from tests.workflows._rules import (
    JOB_RULES,
    WORKFLOW_RULES,
    codeql_no_build_step,
    codeql_registry_pin,
    codeql_security_events_write,
    codeql_security_extended,
    codeql_single_sarif_upload,
    door_no_if,
    needs_resolve,
    nightly_artifacts,
    nightly_coverage_reports,
    nightly_door_call,
    no_bare_pytest,
    no_event_splicing_in_run,
    no_heredoc,
    no_pip_install,
    publish_no_cache_restore,
    unique_step_ids,
    uses_tests_door,
    weekly_artifacts,
    weekly_lowest_direct,
)
from tests.workflows.bites._workflow_fixture import mutate_sample, step_with


def _job_from(stem: str, key: str) -> Job:
    return workflow(stem).jobs[key]


def _codeql_analyze() -> Job:
    return _job_from("codeql", "analyze")


def _nightly_test() -> Job:
    return _job_from("nightly", "test")


def _nightly_coverage() -> Job:
    return _job_from("nightly", "coverage")


def _weekly_lowest() -> Job:
    return _job_from("weekly", "lowest-direct-resolution")


@pytest.mark.parametrize(
    ("rule", "broken"),
    [
        (needs_resolve, mutate_sample(needs=("ghost-job",))),
        (no_event_splicing_in_run, mutate_sample(steps=(step_with(run="echo ${{ github.event.x }}"),))),
        (no_event_splicing_in_run, mutate_sample(steps=(step_with(run="echo ${{github.event.x}}"),))),
        (no_event_splicing_in_run, mutate_sample(steps=(step_with(run="echo ${{ (github.event.x) }}"),))),
        (no_event_splicing_in_run, mutate_sample(steps=(step_with(run="echo ${{ tojson(github.event) }}"),))),
        (no_event_splicing_in_run, mutate_sample(steps=(step_with(run="echo ${{ github['event'].x }}"),))),
        (no_bare_pytest, mutate_sample(steps=(step_with(name="Bite", run="python -m pytest"),))),
        (
            no_bare_pytest,
            mutate_sample(steps=(step_with(name="Bite", run="pytest", env={"UNRELATED": "-m not slow"}),)),
        ),
        (no_bare_pytest, mutate_sample(steps=(step_with(name="Bite", run='git commit -m "msg" && pytest'),))),
        (no_pip_install, mutate_sample(steps=(step_with(name="Bite", run="pip install x"),))),
        (no_pip_install, mutate_sample(steps=(step_with(name="Bite", run="pip3 install x"),))),
        (no_pip_install, mutate_sample(steps=(step_with(name="Bite", run="pip --no-cache-dir install x"),))),
        (
            no_pip_install,
            mutate_sample(steps=(step_with(name="Bite", run="pip \\\n  --no-cache-dir install x"),)),
        ),
        (no_heredoc, mutate_sample(steps=(step_with(run="cat <<EOF"),))),
        (no_heredoc, mutate_sample(steps=(step_with(run="cat <<'PY' > x.py"),))),
        (no_heredoc, mutate_sample(steps=(step_with(run="python <<PYCODE"),))),
        (
            unique_step_ids,
            mutate_sample(steps=(step_with(id="same"), step_with(id="same"))),
        ),
        (
            codeql_security_events_write,
            _codeql_analyze().model_copy(update={"permissions": {}}),
        ),
        (
            codeql_registry_pin,
            _codeql_analyze().model_copy(
                update={
                    "steps": tuple(
                        step.model_copy(update={"uses": step.uses.split("@")[0] + "@" + "0" * 40})
                        if step.uses and "codeql-action" in step.uses
                        else step
                        for step in _codeql_analyze().steps
                    )
                }
            ),
        ),
        (
            codeql_security_extended,
            _codeql_analyze().model_copy(
                update={
                    "steps": tuple(
                        step.model_copy(update={"with_": {"queries": "default"}})
                        if step.uses and "codeql-action/init" in step.uses
                        else step
                        for step in _codeql_analyze().steps
                    )
                }
            ),
        ),
        (
            codeql_no_build_step,
            _codeql_analyze().model_copy(
                update={
                    "steps": tuple(
                        [*_codeql_analyze().steps]
                        + [
                            Step.create(
                                {
                                    "name": "Build",
                                    "run": "python -m build",
                                    "line": 99,
                                }
                            )
                        ]
                    )
                }
            ),
        ),
        (
            codeql_single_sarif_upload,
            _codeql_analyze().model_copy(
                update={
                    "steps": tuple(
                        list(_codeql_analyze().steps)
                        + [
                            Step.create(
                                {
                                    "name": "Upload SARIF",
                                    "uses": f"github/codeql-action/upload-sarif@{'0' * 40}",
                                    "line": 100,
                                }
                            )
                        ]
                    )
                }
            ),
        ),
        (
            nightly_door_call,
            _nightly_test().model_copy(
                update={
                    "steps": tuple(
                        step for step in _nightly_test().steps if not (step.uses and "run-tests" in step.uses)
                    )
                },
            ),
        ),
        (
            nightly_coverage_reports,
            _nightly_coverage().model_copy(
                update={
                    "steps": tuple(
                        step
                        for step in _nightly_coverage().steps
                        if not (step.run and "scripts.coverage_reports" in step.run)
                    )
                },
            ),
        ),
        (
            nightly_coverage_reports,
            _nightly_test().model_copy(
                update={
                    "steps": _nightly_test().steps
                    + (
                        Step.create(
                            {
                                "name": "Early reports",
                                "run": ".venv/bin/python -m scripts.coverage_reports",
                                "line": 99,
                            }
                        ),
                    )
                },
            ),
        ),
        (
            weekly_lowest_direct,
            _weekly_lowest().model_copy(
                update={
                    "steps": tuple(
                        step
                        for step in _weekly_lowest().steps
                        if not (step.run and "uv pip compile" in step.run)
                    )
                },
            ),
        ),
    ],
)
def test_a_rule_names_the_injected_violation(rule, broken) -> None:
    from tests.workflows.bites._assertions import assert_rule_names_the_injected_violation

    assert_rule_names_the_injected_violation(rule, broken)


_WORKFLOW_BY_RULE = {
    RuleId.CODEQL_TRIGGERS: "codeql",
    RuleId.NIGHTLY_TRIGGERS: "nightly",
    RuleId.NIGHTLY_NAME: "nightly",
    RuleId.NIGHTLY_CONCURRENCY: "nightly",
    RuleId.WEEKLY_TRIGGERS: "weekly",
    RuleId.CI_PACKAGING_READ_ONLY: "packaging",
    RuleId.CI_SECURITY_PERMISSIONS: "ci",
}

_WORKFLOW_MUTATIONS: dict[RuleId, dict[str, object]] = {
    RuleId.CODEQL_TRIGGERS: {"on_": {}},
    RuleId.NIGHTLY_TRIGGERS: {"on_": {}},
    RuleId.WEEKLY_TRIGGERS: {"on_": {}},
    RuleId.DECLARES_PERMISSIONS: {"permissions": {}},
    RuleId.HAS_TRIGGER: {"on_": {}},
    RuleId.NIGHTLY_NAME: {"name": "CI"},
    RuleId.NIGHTLY_CONCURRENCY: {"concurrency": None},
    RuleId.CI_PACKAGING_READ_ONLY: {"permissions": {}},
    RuleId.CI_SECURITY_PERMISSIONS: {"permissions": {}},
}

_NIGHTLY_CONCURRENCY_MUTANTS = {
    "shares-a-group": {
        "concurrency": {
            "group": "Nightly-${{ github.ref }}",
            "cancel-in-progress": "${{ github.event_name == 'workflow_dispatch' }}",
        }
    },
    "cancels-the-schedule": {
        "concurrency": {
            "group": "${{ github.workflow }}-${{ github.event_name }}-${{ github.ref }}",
            "cancel-in-progress": True,
        }
    },
    "string-group": {"concurrency": "Nightly"},
}


@pytest.mark.parametrize(
    ("rule", "broken"),
    [
        (
            rule,
            workflow(_WORKFLOW_BY_RULE.get(rule.name, "ci")).model_copy(
                update=_WORKFLOW_MUTATIONS.get(rule.name, {"on_": {}})
            ),
        )
        for rule in WORKFLOW_RULES
        if rule.name in _WORKFLOW_MUTATIONS
    ],
)
def test_a_workflow_rule_names_the_injected_violation(rule, broken: Workflow) -> None:
    findings = list(rule.check(broken))
    assert findings and findings[0].rule is rule.name


def test_every_job_rule_is_a_rule_id_enum_member() -> None:
    """Mutant: passing RuleId.value or a literal string erases enum identity."""
    names = [rule.name for rule in (*JOB_RULES, *WORKFLOW_RULES)]
    assert all(type(name) is RuleId for name in names)
    assert len(names) == len(set(names))
    assert set(names) == set(RuleId) - {
        RuleId.CACHE_KEY_ADMISSION,
        RuleId.CACHE_KEY_RENDER,
        RuleId.CONTINUE_ON_ERROR,
    }


def test_every_workflow_rule_is_a_rule_id_enum_member() -> None:
    """Mutant: passing RuleId.value or a literal string erases enum identity."""
    names = [rule.name for rule in WORKFLOW_RULES]
    assert all(type(name) is RuleId for name in names)
    assert len(names) == len(set(names))


@pytest.mark.parametrize("mutation", list(_NIGHTLY_CONCURRENCY_MUTANTS.values()))
def test_each_nightly_concurrency_defect_reds_the_rule(mutation: dict[str, object]) -> None:
    """One shared group cancels the schedule; cancel-in-progress: true always cancels it."""
    rule = next(rule for rule in WORKFLOW_RULES if rule.name is RuleId.NIGHTLY_CONCURRENCY)
    findings = list(rule.check(workflow("nightly").model_copy(update=mutation)))
    assert findings


def test_the_live_nightly_concurrency_satisfies_its_rule() -> None:
    """The quiet side: the repository's own nightly.yml yields no concurrency finding."""
    rule = next(rule for rule in WORKFLOW_RULES if rule.name is RuleId.NIGHTLY_CONCURRENCY)
    assert not list(rule.check(workflow("nightly")))


@pytest.mark.parametrize(
    ("rule", "stem", "rule_id"),
    [
        (nightly_artifacts, "nightly", RuleId.NIGHTLY_ARTIFACTS),
        (weekly_artifacts, "weekly", RuleId.WEEKLY_ARTIFACTS),
    ],
)
def test_artifact_bites_names_missing_artifacts(rule, stem, rule_id) -> None:
    wf = workflow(stem)
    jobs = {
        key: job.model_copy(
            update={"steps": tuple(s for s in job.steps if "upload-artifact" not in (s.uses or ""))}
        )
        for key, job in wf.jobs.items()
    }
    broken = wf.model_copy(update={"jobs": jobs})
    findings = list(rule(broken))
    assert findings
    assert findings[0].rule is rule_id


def test_an_escaped_unquoted_export_value_is_honoured() -> None:
    filtered = mutate_sample(steps=(step_with(name="Bite", run="export PYTEST_ADDOPTS=-m\\ slow; pytest"),))
    assert not list(no_bare_pytest(parent_workflow(filtered), filtered))


def test_quoted_parentheses_do_not_change_scope() -> None:
    for run in (
        '(export PYTEST_ADDOPTS="-m slow)"; pytest)',
        "(export PYTEST_ADDOPTS=\"-m 'not (browser or slow)'\"; pytest)",
        'then (export PYTEST_ADDOPTS="-m slow"; pytest)',
    ):
        filtered = mutate_sample(steps=(step_with(name="Bite", run=run),))
        assert not list(no_bare_pytest(parent_workflow(filtered), filtered)), run


def test_an_export_inside_the_same_subshell_filters_its_pytest() -> None:
    scoped = mutate_sample(steps=(step_with(name="Bite", run='(export PYTEST_ADDOPTS="-m slow"; pytest)'),))
    assert not list(no_bare_pytest(parent_workflow(scoped), scoped))


def test_an_export_only_filters_subsequent_invocations() -> None:
    ordered = mutate_sample(
        steps=(step_with(name="Bite", run='pytest; export PYTEST_ADDOPTS="-m slow"; pytest'),)
    )
    assert len(list(no_bare_pytest(parent_workflow(ordered), ordered))) == 1


def test_a_nested_quote_export_value_is_honoured() -> None:
    filtered = mutate_sample(
        steps=(
            step_with(
                name="Bite",
                run="export PYTEST_ADDOPTS=\"-m 'not (browser or slow)'\"; pytest",
            ),
        )
    )
    assert not list(no_bare_pytest(parent_workflow(filtered), filtered))


def test_two_pytest_invocations_yield_two_findings() -> None:
    mixed = mutate_sample(steps=(step_with(name="Bite", run="pytest -m slow; pytest"),))
    assert len(list(no_bare_pytest(parent_workflow(mixed), mixed))) == 1
    broken = mutate_sample(steps=(step_with(name="Bite", run="pytest; pytest"),))
    assert len(list(no_bare_pytest(parent_workflow(broken), broken))) == 2


def test_a_job_with_a_direct_pytest_must_use_the_door() -> None:
    broken = mutate_sample(steps=(step_with(name="Bite", run="pytest"),))
    assert list(uses_tests_door(parent_workflow(broken), broken))


def test_a_door_step_without_if_is_clean() -> None:
    clean = mutate_sample(
        steps=(
            step_with(name="Door", uses="$/.github/actions/run-tests"),
            step_with(name="Prove", run="true"),
        )
    )
    assert not list(door_no_if(parent_workflow(clean), clean))


def test_a_door_step_with_if_false_is_refused() -> None:
    """Planting step-level if:false on the door must be named file:line."""
    door = step_with(name="Door", uses="$/.github/actions/run-tests").model_copy(
        update={"if": "${{ false }}"}
    )
    broken = mutate_sample(steps=(door, step_with(name="Prove", run="true")))
    findings = list(door_no_if(parent_workflow(broken), broken))
    assert findings
    assert findings[0].rule is RuleId.DOOR_NO_IF
    assert parent_workflow(broken).path.name in findings[0].message


def test_a_direct_pytest_under_if_false_is_still_bare_pytest() -> None:
    """`if: false` does not bypass the sealed no-bare-pytest rule."""
    base = step_with(name="Bite", run="pytest")
    broken = mutate_sample(steps=(base.model_copy(update={"if": "${{ false }}"}),))
    assert list(no_bare_pytest(parent_workflow(broken), broken))


def test_an_inline_marker_filter_is_not_a_bare_suite_run() -> None:
    filtered = mutate_sample(steps=(step_with(name="Bite", run="PYTEST_ADDOPTS='-m slow' pytest"),))
    assert not list(no_bare_pytest(parent_workflow(filtered), filtered))


def test_publish_ancestry_cache_restore_is_named() -> None:
    """A cache restore planted in the publish job is named file:line."""
    publish = _job_from("release", "publish")
    restore = Step.create(
        {
            "name": "Cached setup",
            "uses": f"astral-sh/setup-uv@{'a' * 40}",
            "with": {"enable-cache": True},
            "line": 112,
        }
    )
    broken = publish.model_copy(update={"steps": (*publish.steps, restore)})
    findings = list(publish_no_cache_restore(parent_workflow(broken), broken))
    assert findings
    assert findings[0].rule is RuleId.PUBLISH_NO_CACHE_RESTORE
    assert "release.yml" in findings[0].message
    assert str(restore.line) in findings[0].message


_PACKAGE = __name__.rsplit(".", 1)[0]
_DECLARED_BY_CHECK = {rule.check: rule.name for rule in (*JOB_RULES, *WORKFLOW_RULES)}


def _bite_name(target: object) -> RuleId | None:
    """The rule id a table entry or module global names, when it is a declared check."""
    check = getattr(target, "check", target)
    return _DECLARED_BY_CHECK.get(check) if isinstance(check, types.FunctionType) else None


def _test_bites(test: types.FunctionType, module: types.ModuleType) -> set[RuleId]:
    """The rule ids one test registers: its table entries and its body calls."""
    found: set[RuleId | None] = set()
    for mark in getattr(test, "pytestmark", ()):
        if mark.name == "parametrize" and len(mark.args) > 1:
            found |= {_bite_name(entry[0] if isinstance(entry, tuple) else entry) for entry in mark.args[1]}
    found |= {_bite_name(getattr(module, name, None)) for name in test.__code__.co_names}
    return {name for name in found if name is not None}


def _registered_bites() -> set[RuleId]:
    """Every rule id an executing bite registers, derived from this package's modules.

    A bite registers through a parametrized entry naming its check, or through a
    body that calls it; deleting either removes the rule from this set.
    """
    registered: set[RuleId] = set()
    for info in pkgutil.iter_modules([str(pathlib.Path(__file__).parent)]):
        module = importlib.import_module(f"{_PACKAGE}.{info.name}")
        for name, test in vars(module).items():
            if name.startswith("test_") and isinstance(test, types.FunctionType):
                registered |= _test_bites(test, module)
    return registered


def test_every_rule_has_a_bite() -> None:
    """Every declared rule is registered by an executing bite; losing one reds."""
    declared = {rule.name for rule in (*JOB_RULES, *WORKFLOW_RULES)}
    assert declared, "no rule is declared, so the census cannot be satisfied"
    uncovered = declared - _registered_bites()
    assert not uncovered, f"rules with no bite: {sorted(uncovered)}"
