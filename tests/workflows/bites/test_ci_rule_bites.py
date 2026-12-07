"""CI rule bites: every CI rule fails on its injected violation."""

from __future__ import annotations

import pytest

from tests.workflows._cache_keys import CACHE_ENDPOINTS, find_unrendered_cache_keys
from tests.workflows._model import Job, Step, parent_workflow, workflow
from tests.workflows._rules import (
    ci_actionlint_hook,
    ci_browser_fpgen_model,
    ci_browser_marker_selection,
    ci_bytecode_compileall,
    ci_coverage_distinct_junit_paths,
    ci_coverage_download_artifacts,
    ci_coverage_floors_enforced,
    ci_coverage_if_always,
    ci_coverage_junit_upload,
    ci_coverage_needs,
    ci_coverage_single_artifact,
    ci_coverage_upload_hidden,
    ci_coverage_uploads_coverage_xml,
    ci_dependency_review_checkout,
    ci_dependency_review_refs,
    ci_gate_jobs_start_from_prepare,
    ci_real_pbkdf2_door,
    ci_release_gated_on_ci,
    ci_secret_scan_fetch_depth,
)


def _job_from(stem: str, key: str) -> Job:
    return workflow(stem).jobs[key]


def _ci_secret_scan() -> Job:
    return _job_from("ci", "secret-scan")


def _ci_dep_review() -> Job:
    return _job_from("ci", "dependency-review")


def _ci_real_pbkdf2() -> Job:
    return _job_from("ci", "real-pbkdf2")


def _ci_actionlint() -> Job:
    return _job_from("ci", "actionlint")


def _ci_test_browser() -> Job:
    return _job_from("ci", "test-browser")


def _ci_battery() -> Job:
    return _job_from("ci", "battery")


def _ci_coverage() -> Job:
    return _job_from("ci", "coverage")


@pytest.mark.parametrize(
    ("rule", "broken"),
    [
        (
            ci_secret_scan_fetch_depth,
            _ci_secret_scan().model_copy(
                update={
                    "steps": tuple(
                        step.model_copy(update={"with_": {"fetch-depth": "1"}})
                        if step.uses and step.uses.startswith("actions/checkout@")
                        else step
                        for step in _ci_secret_scan().steps
                    )
                }
            ),
        ),
        (
            ci_dependency_review_checkout,
            _ci_dep_review().model_copy(
                update={
                    "steps": tuple(
                        step
                        for step in _ci_dep_review().steps
                        if not (step.uses and step.uses.startswith("actions/checkout@"))
                    )
                },
            ),
        ),
        (
            ci_dependency_review_refs,
            _ci_dep_review().model_copy(
                update={
                    "steps": tuple(
                        step.model_copy(update={"with_": {"base-ref": "refs/heads/main"}})
                        if step.uses and "dependency-review-action@" in step.uses
                        else step
                        for step in _ci_dep_review().steps
                    )
                }
            ),
        ),
        (
            ci_real_pbkdf2_door,
            _ci_real_pbkdf2().model_copy(
                update={
                    "steps": tuple(
                        step.model_copy(update={"if_": "${{ false }}"})
                        if step.uses and "run-tests" in step.uses
                        else step
                        for step in _ci_real_pbkdf2().steps
                    )
                }
            ),
        ),
        (
            ci_actionlint_hook,
            _ci_actionlint().model_copy(
                update={
                    "steps": tuple(
                        step.model_copy(update={"run": ""})
                        if step.run and ".venv/bin/pre-commit run actionlint --all-files" in step.run
                        else step
                        for step in _ci_actionlint().steps
                    )
                }
            ),
        ),
        (
            ci_browser_marker_selection,
            _ci_test_browser().model_copy(
                update={
                    "steps": tuple(
                        step.model_copy(
                            update={
                                "with_": {
                                    **step.with_,
                                    "marker": "not (browser or slow or real_pbkdf2)",
                                }
                            }
                        )
                        if step.uses and "run-tests" in step.uses
                        else step
                        for step in _ci_test_browser().steps
                    )
                }
            ),
        ),
        (
            ci_browser_marker_selection,
            _ci_test_browser().model_copy(
                update={
                    "steps": tuple(
                        step.model_copy(update={"with_": {**step.with_, "browser": "false"}})
                        if step.uses and "run-tests" in step.uses
                        else step
                        for step in _ci_test_browser().steps
                    )
                }
            ),
        ),
        (
            ci_bytecode_compileall,
            _ci_battery().model_copy(
                update={
                    "steps": tuple(
                        step.model_copy(update={"run": ""}) if step.run and "compileall" in step.run else step
                        for step in _ci_battery().steps
                    )
                }
            ),
        ),
        (
            ci_coverage_needs,
            _ci_coverage().model_copy(update={"needs": ("battery",)}),
        ),
        (
            ci_coverage_if_always,
            _ci_coverage().model_copy(update={"if_": "${{ false }}"}),
        ),
        (
            ci_coverage_download_artifacts,
            _ci_coverage().model_copy(
                update={
                    "steps": tuple(
                        step
                        for step in _ci_coverage().steps
                        if not (step.uses and "download-artifact" in step.uses)
                    )
                }
            ),
        ),
        (
            ci_coverage_upload_hidden,
            _ci_battery().model_copy(
                update={
                    "steps": tuple(
                        step.model_copy(
                            update={"with_": {"path": ".coverage*", "include-hidden-files": False}}
                        )
                        if step.uses
                        and "upload-artifact" in step.uses
                        and str(step.with_.get("path", "")) == ".coverage*"
                        else step
                        for step in _ci_battery().steps
                    )
                }
            ),
        ),
        (
            ci_coverage_junit_upload,
            _ci_battery().model_copy(
                update={
                    "steps": tuple(
                        step
                        for step in _ci_battery().steps
                        if not (
                            step.uses
                            and "upload-artifact" in step.uses
                            and "junit" in str(step.with_.get("name", "")).lower()
                        )
                    )
                }
            ),
        ),
        (
            ci_coverage_distinct_junit_paths,
            _ci_coverage().model_copy(
                update={
                    "steps": tuple(
                        step.model_copy(update={"with_": {**step.with_, "path": "junit/shared"}})
                        if step.uses
                        and "download-artifact" in step.uses
                        and "junit" in str(step.with_.get("name", "")).lower()
                        else step
                        for step in _ci_coverage().steps
                    )
                }
            ),
        ),
        (
            ci_coverage_uploads_coverage_xml,
            _ci_coverage().model_copy(
                update={
                    "steps": tuple(
                        step
                        for step in _ci_coverage().steps
                        if not (
                            step.uses
                            and "codecov" in str(step.uses)
                            and "coverage.xml" in str(step.with_.get("files", ""))
                        )
                    )
                }
            ),
        ),
        (
            ci_coverage_single_artifact,
            _ci_coverage().model_copy(
                update={
                    "steps": tuple(
                        list(_ci_coverage().steps)
                        + [
                            step.model_copy(update={"name": "Extra artifact"})
                            for step in _ci_coverage().steps
                            if step.uses and "upload-artifact" in step.uses
                        ][:1]
                    )
                }
            ),
        ),
        (
            ci_gate_jobs_start_from_prepare,
            _job_from("ci", "ruff").model_copy(
                update={
                    "steps": tuple(
                        step
                        for step in _job_from("ci", "ruff").steps
                        if not (step.uses and str(step.uses).startswith("$/.github/actions/prepare"))
                    )
                }
            ),
        ),
    ],
)
def test_ci_rule_names_the_injected_violation(rule, broken) -> None:
    _assert_rule_names_the_injected_violation(rule, broken)


def _assert_rule_names_the_injected_violation(rule, broken) -> None:
    parent = parent_workflow(broken)
    findings = list(rule(parent, broken))
    assert findings
    assert findings[0].workflow == broken.workflow
    assert findings[0].job == broken.key
    assert findings[0].rule == rule.__name__.replace("_", "-")
    assert parent.path.name in findings[0].message


def _enforce_before_combine() -> tuple[Step, ...]:
    """The live coverage steps with the floor step moved ahead of the combine."""
    steps = _ci_coverage().steps
    enforce = next(step for step in steps if step.run and "scripts.coverage_gate" in step.run)
    combine = next(step for step in steps if step.run and "coverage combine" in step.run)
    rest = tuple(step for step in steps if step is not enforce)
    index = rest.index(combine)
    return (*rest[:index], enforce, *rest[index:])


_COVERAGE_FLOOR_BITES = (
    (
        ci_coverage_floors_enforced,
        _ci_coverage().model_copy(
            update={
                "steps": tuple(
                    step
                    for step in _ci_coverage().steps
                    if not (step.run and "scripts.coverage_gate" in step.run)
                    and not (step.run and "scripts.coverage_floor_gate" in step.run)
                )
            }
        ),
    ),
    (
        ci_coverage_floors_enforced,
        _ci_coverage().model_copy(
            update={
                "steps": tuple(
                    step.model_copy(update={"run": ".venv/bin/python -m scripts.coverage_floor_gate"})
                    if step.run and "scripts.coverage_gate" in step.run
                    else step
                    for step in _ci_coverage().steps
                )
            }
        ),
    ),
    (
        ci_coverage_floors_enforced,
        _ci_coverage().model_copy(
            update={
                "steps": tuple(
                    step.model_copy(update={"run": ".venv/bin/python -m scripts.coverage_gate"})
                    if step.run and "scripts.coverage_floor_gate" in step.run
                    else step
                    for step in _ci_coverage().steps
                )
            }
        ),
    ),
    (
        ci_coverage_floors_enforced,
        _ci_coverage().model_copy(update={"steps": _enforce_before_combine()}),
    ),
    (
        ci_coverage_floors_enforced,
        _ci_coverage().model_copy(
            update={
                "steps": tuple(
                    step.model_copy(update={"run": "# scripts.coverage_gate\n# scripts.coverage_floor_gate"})
                    if step.run and "scripts.coverage_gate" in step.run
                    else step
                    for step in _ci_coverage().steps
                )
            }
        ),
    ),
)


@pytest.mark.parametrize(("rule", "broken"), _COVERAGE_FLOOR_BITES)
def test_the_coverage_floor_rule_names_each_breach(rule, broken) -> None:
    _assert_rule_names_the_injected_violation(rule, broken)


def test_release_gating_names_a_publish_job_detached_from_ci() -> None:
    """A publish job whose needs no longer reach ci is reported by name."""
    release = workflow("release")
    broken = release.model_copy(
        update={
            "jobs": {
                key: (value.model_copy(update={"needs": ("released",)}) if key == "publish-build" else value)
                for key, value in release.jobs.items()
            }
        }
    )
    findings = list(ci_release_gated_on_ci(broken))
    assert findings
    assert all(item.rule == "ci-release-gated-on-ci" for item in findings)
    assert "publish-build" in {item.job for item in findings}
    assert all(release.path.name in item.message for item in findings)


def test_the_old_missing_dollar_cache_key_is_named_at_its_line(tmp_path, monkeypatch) -> None:
    ghost = tmp_path / "ghost.yml"
    _ghost_cache(ghost, "actions/cache@", _UNRENDERED_KEY)
    expected = next(i for i, line in enumerate(ghost.read_text().splitlines(), 1) if "key: camoufox" in line)
    monkeypatch.setattr("tests.workflows._cache_keys.cache_documents", lambda: (ghost,))
    findings = list(find_unrendered_cache_keys())
    assert any(item.line == expected and ghost.name in item.message for item in findings), findings


_COMPOSITE_WITHOUT_FPGEN = "runs:\n  using: composite\n  steps:\n    - run: echo ready\n"
_COMPOSITE_WITH_FPGEN = (
    "runs:\n  using: composite\n  steps:\n    - run: .venv/bin/python -c "
    '"from camoufox.fpgen_model import ensure_fpgen_model; ensure_fpgen_model()"\n'
)


def test_a_door_action_without_the_fpgen_install_is_named(tmp_path, monkeypatch) -> None:
    """Deleting the fpgen step from the door action reds, naming the action file."""
    action = tmp_path / "action.yml"
    action.write_text(_COMPOSITE_WITHOUT_FPGEN, encoding="utf-8")
    monkeypatch.setattr("tests.workflows._ci_rules._door_action_path", lambda _uses: action)
    findings = list(ci_browser_fpgen_model(workflow("ci"), _ci_test_browser()))
    assert findings
    assert findings[0].rule == "ci-browser-fpgen-model"
    assert "action.yml" in findings[0].message


def test_a_door_action_with_the_fpgen_install_is_quiet(tmp_path, monkeypatch) -> None:
    """The same action with the install step present is accepted."""
    action = tmp_path / "action.yml"
    action.write_text(_COMPOSITE_WITH_FPGEN, encoding="utf-8")
    monkeypatch.setattr("tests.workflows._ci_rules._door_action_path", lambda _uses: action)
    assert not list(ci_browser_fpgen_model(workflow("ci"), _ci_test_browser()))


def test_a_remote_door_is_refused_rather_than_assumed_clean(tmp_path, monkeypatch) -> None:
    """A door that is not the local composite action cannot be verified."""
    monkeypatch.setattr("tests.workflows._ci_rules._door_action_path", lambda _uses: None)
    findings = list(ci_browser_fpgen_model(workflow("ci"), _ci_test_browser()))
    assert findings
    assert "local composite action" in findings[0].message


_CACHE_ENDPOINTS_PINNED = ("actions/cache@", "actions/cache/restore@", "actions/cache/save@")
_UNRENDERED_KEY = "camoufox-${{ runner.os }}-{{ hashFiles('pyproject.toml') }}"
_RENDERED_KEY = "camoufox-${{ runner.os }}-${{ steps.browser-asset.outputs.digest }}"


def _ghost_cache(path, endpoint: str, key: str) -> None:
    path.write_text(
        "name: Ghost\non: push\njobs:\n  j:\n    runs-on: ubuntu-24.04\n"
        f"    steps:\n      - uses: {endpoint}" + "a" * 40 + "\n"
        f"        with:\n          key: {key}\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize("endpoint", _CACHE_ENDPOINTS_PINNED)
def test_an_unrendered_key_is_refused_on_every_cache_endpoint(tmp_path, monkeypatch, endpoint: str) -> None:
    """A restore-only or save-only step is validated exactly like a combined cache step."""
    assert endpoint in CACHE_ENDPOINTS, "the endpoint declaration must cover this pinned endpoint"
    ghost = tmp_path / "ghost.yml"
    _ghost_cache(ghost, endpoint, _UNRENDERED_KEY)
    monkeypatch.setattr("tests.workflows._cache_keys.cache_documents", lambda: (ghost,))
    findings = list(find_unrendered_cache_keys())
    assert any("malformed cache expression in key" in f.message for f in findings), findings


@pytest.mark.parametrize("endpoint", _CACHE_ENDPOINTS_PINNED)
def test_a_rendered_key_is_quiet_on_every_cache_endpoint(tmp_path, monkeypatch, endpoint: str) -> None:
    """The same endpoint with a rendered key stays quiet, so the rule is not blanket."""
    ghost = tmp_path / "ghost.yml"
    _ghost_cache(ghost, endpoint, _RENDERED_KEY)
    monkeypatch.setattr("tests.workflows._cache_keys.cache_documents", lambda: (ghost,))
    assert not list(find_unrendered_cache_keys())
